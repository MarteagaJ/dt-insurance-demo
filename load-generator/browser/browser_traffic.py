"""Always-on real-browser sessions for Dynatrace RUM (Lakeside Mutual demo).

Each worker loops forever. Every session runs in a new browser context (so each one is a new RUM session) and runs
one weighted journey:

  portal          login as one of the seeded customers -> policies -> quote -> claim -> billing (-> profile)
  anonymous       landing page -> instant estimate(s) -> leaves (sometimes via the login page)
  agent_console   call-center console, signed in as one of the agents: search customers, open customer rows
  underwriter     underwriter console (read-only), signed in as one of the underwriters: policies, quote requests,
                  customers, detail pages

Who signs in comes from demo_users.py (skewed, so some people return far more often than others). Each person keeps
"their" browser between sessions: the same device, locale and time zone, and their cookies and localStorage (kept
in memory), so Dynatrace sees returning users. Anonymous visitors get a fresh random browser every time.
The apps show the signed-in user in #lm-signed-in-user; Dynatrace RUM captures it from there (no identifyUser call).

Selectors use the data-testid attributes added to the frontends, with text/role/CSS fallbacks.
Every error is caught and logged, the browser is relaunched if it crashes, and a heartbeat is logged.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import signal
import sys
import time
import zlib
from collections import Counter
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

from playwright.async_api import Browser, BrowserContext, Locator, Page, Playwright, async_playwright

from demo_users import AGENT_POPULATION, CUSTOMERS, UNDERWRITER_POPULATION, Customer, Staff


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


TARGET_BASE_URL = _env("TARGET_BASE_URL", "http://web-gateway:8000").rstrip("/")
AGENT_CONSOLE_URL = _env("AGENT_CONSOLE_URL", "http://web-gateway:8001").rstrip("/")
UNDERWRITER_CONSOLE_URL = _env("UNDERWRITER_CONSOLE_URL", "http://web-gateway:8002").rstrip("/")
BROWSER_CONCURRENCY = max(1, int(_env("BROWSER_CONCURRENCY", "2")))
BROWSER_PAUSE_SECONDS = float(_env("BROWSER_PAUSE_SECONDS", "5"))
BROWSER_HEADLESS = _env("BROWSER_HEADLESS", "true").lower() != "false"
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL") or None  # e.g. "chrome" to use a locally installed Chrome
HEARTBEAT_SECONDS = float(_env("HEARTBEAT_SECONDS", "60"))
JOURNEY_TIMEOUT_SECONDS = float(_env("JOURNEY_TIMEOUT_SECONDS", "240"))
NAV_TIMEOUT_MS = int(_env("NAV_TIMEOUT_MS", "30000"))
ELEMENT_TIMEOUT_MS = int(_env("ELEMENT_TIMEOUT_MS", "8000"))
THINK_MIN_SECONDS = float(_env("THINK_MIN_SECONDS", "1"))
THINK_MAX_SECONDS = float(_env("THINK_MAX_SECONDS", "5"))
PERSIST_BROWSER_STATE = _env("PERSIST_BROWSER_STATE", "true").lower() != "false"
SIGN_OUT_PROBABILITY = float(_env("SIGN_OUT_PROBABILITY", "0.15"))  # console staff who sign out at the end
JOURNEY_WEIGHTS = {
    "portal": float(_env("JOURNEY_WEIGHT_PORTAL", "5")),
    "anonymous": float(_env("JOURNEY_WEIGHT_ANONYMOUS", "3")),
    "agent_console": float(_env("JOURNEY_WEIGHT_AGENT", "2")),
    "underwriter": float(_env("JOURNEY_WEIGHT_UNDERWRITER", "1.5")),
}
WATCHDOG_SECONDS = float(_env("WATCHDOG_SECONDS", "600"))
LAUNCH_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]

logging.basicConfig(
    level=_env("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("browser-traffic")

DESKTOP_PROFILES = [
    {"ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
     "viewports": [(1920, 1080), (1536, 864), (1366, 768)]},
    {"ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
     "viewports": [(1920, 1080), (1440, 900)]},
    {"ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
     "viewports": [(1440, 900), (1680, 1050), (2560, 1440)]},
    {"ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
     "viewports": [(1440, 900), (1280, 800)]},
    {"ua": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
     "viewports": [(1920, 1080), (1280, 1024)]},
]
MOBILE_DEVICES = ["iPhone 13", "iPhone 14 Pro Max", "Pixel 7", "Galaxy S9+", "iPad Mini"]
LOCALES = [("en-US", "America/New_York"), ("de-CH", "Europe/Zurich"), ("fr-CH", "Europe/Zurich"),
           ("en-GB", "Europe/London"), ("de-DE", "Europe/Berlin"), ("en-US", "America/Chicago")]
POSTAL_CODES = ["8640", "8001", "3011", "4051", "1201", "6003", "9000", "8400"]
CLAIM_TEXT = ["Rear-end collision in a car park", "Water damage after a burst pipe", "Hail damage on the roof",
              "Bicycle stolen from the garage", "Broken windscreen from a stone chip", "Physiotherapy after a fall"]
SEARCH_TERMS = ["Max", "Mu", "Anna", "Rahel", "Robbie", "Meier", "Lea", "Da"]


class Stats:
    def __init__(self) -> None:
        self.ok: Counter = Counter()
        self.failed: Counter = Counter()
        self.step_errors: Counter = Counter()
        self.users: Counter = Counter()
        self.browser_restarts = 0
        self.last_success = time.monotonic()
        self.started = time.monotonic()


STATS = Stats()


# ------------------------------------------------------------------------------------------------
# Browser management
# ------------------------------------------------------------------------------------------------
class BrowserManager:
    def __init__(self, playwright: Playwright) -> None:
        self.playwright = playwright
        self.browser: Optional[Browser] = None
        self.lock = asyncio.Lock()

    async def get(self) -> Browser:
        async with self.lock:
            if self.browser is None or not self.browser.is_connected():
                if self.browser is not None:
                    STATS.browser_restarts += 1
                    log.warning("browser disconnected, relaunching (restart #%d)", STATS.browser_restarts)
                    await self._close_quietly()
                self.browser = await self.playwright.chromium.launch(
                    headless=BROWSER_HEADLESS, args=LAUNCH_ARGS, channel=BROWSER_CHANNEL)
                log.info("chromium %s launched (headless=%s)", self.browser.version, BROWSER_HEADLESS)
            return self.browser

    async def restart(self, reason: str) -> None:
        async with self.lock:
            STATS.browser_restarts += 1
            log.warning("restarting browser (%s), restart #%d", reason, STATS.browser_restarts)
            await self._close_quietly()
            self.browser = None

    async def _close_quietly(self) -> None:
        try:
            if self.browser is not None:
                await asyncio.wait_for(self.browser.close(), timeout=15)
        except Exception:  # noqa: BLE001
            pass

    async def close(self) -> None:
        async with self.lock:
            await self._close_quietly()


# Cookies and localStorage per signed-in person ("customer:<email>", "agent:<email>", ...), so the next session of
# the same person continues in "their" browser. In memory only: a restart makes everyone a new visitor once.
BROWSER_STATE: Dict[str, Any] = {}


async def new_context(browser: Browser, playwright: Playwright, persona: Optional[str] = None) -> BrowserContext:
    """A random browser for anonymous visitors; a stable one (device, locale, stored state) for a known person."""
    rng = random.Random(zlib.crc32(persona.encode())) if persona else random
    locale, tz = rng.choice(LOCALES)
    extra: Dict[str, Any] = {"locale": locale, "timezone_id": tz}
    if persona and PERSIST_BROWSER_STATE and persona in BROWSER_STATE:
        extra["storage_state"] = BROWSER_STATE[persona]
    staff = persona is not None and not persona.startswith("customer:")
    if rng.random() < (0.05 if staff else 0.3):  # staff work at a desk
        names = [n for n in MOBILE_DEVICES if n in playwright.devices] or ["Pixel 7"]
        device = dict(playwright.devices[rng.choice(names)])
        device.pop("default_browser_type", None)
        return await browser.new_context(**device, **extra)
    profile = rng.choice(DESKTOP_PROFILES)
    width, height = rng.choice(profile["viewports"])
    return await browser.new_context(user_agent=profile["ua"], viewport={"width": width, "height": height}, **extra)


async def save_state(context: BrowserContext, persona: Optional[str]) -> None:
    if persona and PERSIST_BROWSER_STATE:
        try:
            BROWSER_STATE[persona] = await asyncio.wait_for(context.storage_state(), timeout=10)
        except Exception:  # noqa: BLE001 - keep the previous state
            pass


# ------------------------------------------------------------------------------------------------
# Page helpers
# ------------------------------------------------------------------------------------------------
async def think(lo: Optional[float] = None, hi: Optional[float] = None) -> None:
    await asyncio.sleep(random.uniform(lo if lo is not None else THINK_MIN_SECONDS,
                                       hi if hi is not None else THINK_MAX_SECONDS))


def target(page: Page, testid: str, fallbacks: Sequence[str] = ()) -> Locator:
    """data-testid first, then the CSS/text fallbacks, combined with Locator.or_()."""
    loc = page.get_by_test_id(testid)
    for selector in fallbacks:
        loc = loc.or_(page.locator(selector))
    return loc.first


async def visible(loc: Locator, timeout: int = ELEMENT_TIMEOUT_MS) -> bool:
    try:
        await loc.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


async def click(page: Page, testid: str, fallbacks: Sequence[str] = (), timeout: int = ELEMENT_TIMEOUT_MS) -> bool:
    loc = target(page, testid, fallbacks)
    if not await visible(loc, timeout):
        return False
    await loc.scroll_into_view_if_needed(timeout=timeout)
    await loc.click(timeout=timeout)
    return True


async def set_value(page: Page, testid: str, value: str, fallbacks: Sequence[str] = ()) -> bool:
    """Fill an input/textarea, choose in a <select>, or pick from a Semantic-UI style dropdown."""
    loc = target(page, testid, fallbacks)
    if not await visible(loc):
        return False
    tag = await loc.evaluate("e => e.tagName.toLowerCase()")
    if tag not in ("input", "select", "textarea"):
        inner = loc.locator("input:not([type=hidden]), select, textarea").first
        if await inner.count() > 0 and not await loc.locator("[role=option], .item").count():
            loc, tag = inner, await inner.evaluate("e => e.tagName.toLowerCase()")
    if tag == "select":
        options = await loc.locator("option").evaluate_all(
            "os => os.map(o => ({v: o.value, t: (o.textContent || '').trim()}))")
        choice = next((o for o in options if value and value.lower() in (o["t"].lower(), o["v"].lower())), None)
        if choice is None:
            usable = [o for o in options if o["v"]]
            choice = random.choice(usable) if usable else (options[0] if options else None)
        if choice is not None:
            await loc.select_option(value=choice["v"])
        return choice is not None
    if tag in ("input", "textarea"):
        await loc.click()
        await loc.fill("")
        await loc.press_sequentially(value, delay=random.randint(30, 110))
        return True
    # Custom dropdown (div role=listbox / .ui.dropdown)
    await loc.click()
    option = loc.locator("[role=option], .item").filter(has_text=value) if value else None
    if option is None or not await option.count():
        option = loc.locator("[role=option], .item")
    count = await option.count()
    if count:
        await option.nth(random.randrange(count) if not value else 0).click()
        return True
    return False


async def goto(page: Page, url: str) -> None:
    await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    try:
        await page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:  # noqa: BLE001 - websockets/long polling can keep the network busy
        pass


async def navigate(page: Page, testid: str, texts: Sequence[str], path: str) -> None:
    """Use the nav link like a real user; fall back to a direct URL."""
    fallbacks = ["a:has-text('%s')" % t for t in texts] + ["nav >> text=%s" % t for t in texts]
    if not await click(page, testid, fallbacks, timeout=4000):
        await goto(page, TARGET_BASE_URL + path)
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass


async def scroll_around(page: Page) -> None:
    for _ in range(random.randint(1, 3)):
        await page.mouse.wheel(0, random.randint(200, 800))
        await asyncio.sleep(random.uniform(0.3, 1.2))


async def step(name: str, coro: Awaitable) -> bool:
    """Run one journey step; a failed step is logged and the journey continues."""
    try:
        await coro
        return True
    except Exception as exc:  # noqa: BLE001
        if _is_browser_crash(exc):
            raise
        STATS.step_errors[name] += 1
        log.info("step %s failed: %s", name, str(exc).splitlines()[0][:200])
        return False


def _is_browser_crash(exc: BaseException) -> bool:
    text = str(exc)
    return any(s in text for s in ("Browser has been closed", "Target crashed", "browser has disconnected",
                                   "Connection closed", "Target page, context or browser has been closed"))


# ------------------------------------------------------------------------------------------------
# Journeys
# ------------------------------------------------------------------------------------------------
async def login(page: Page, customer: Customer) -> None:
    if not await click(page, "nav-login", ["a:has-text('Login')", "a:has-text('Log in')", "a:has-text('Sign in')"],
                       timeout=3000):
        await goto(page, TARGET_BASE_URL + "/login")
    ok = await set_value(page, "login-email", customer.email, ["input[type=email]", "input[name=email]"])
    ok = await set_value(page, "login-password", customer.password,
                         ["input[type=password]", "input[name=password]"]) and ok
    if not ok:
        raise RuntimeError("login form not found")
    await think(0.3, 1.0)
    if not await click(page, "login-submit", ["button[type=submit]", "button:has-text('Log in')",
                                              "button:has-text('Login')", "button:has-text('Sign in')"]):
        await page.keyboard.press("Enter")
    await page.wait_for_load_state("networkidle", timeout=15000)
    # The menu bar now shows the customer in #lm-signed-in-user, which Dynatrace RUM captures as the user identifier.
    if not await visible(target(page, "signed-in-user", ["#lm-signed-in-user"]), timeout=10000):
        raise RuntimeError("login did not complete for %s" % customer.email)


async def staff_sign_in(page: Page, base_url: str, staff: Staff) -> None:
    """Console sign-in (no password). A returning staff member's browser is usually still signed in."""
    signed_in = target(page, "signed-in-user", ["#lm-signed-in-user"])
    if await visible(signed_in, timeout=3000):
        if await signed_in.get_attribute("data-user-email") == staff.email:
            return
        await click(page, "staff-signout", ["[aria-label='Sign out']"], timeout=3000)
    if not await click(page, "nav-signin", ["a:has-text('Sign in')"], timeout=3000):
        await goto(page, base_url + "/signin")
    await think(0.5, 1.5)
    if not await set_value(page, "staff-select", staff.email, ["select[name=staff]"]):
        raise RuntimeError("staff sign-in form not found")
    if not await click(page, "staff-signin", ["button:has-text('Sign in')"]):
        raise RuntimeError("staff sign-in button not found")
    if not await visible(signed_in, timeout=10000):
        raise RuntimeError("staff sign-in did not complete for %s" % staff.email)
    await think(0.5, 2.0)


async def staff_sign_out(page: Page) -> None:
    if random.random() < SIGN_OUT_PROBABILITY:
        await click(page, "staff-signout", ["[aria-label='Sign out']"], timeout=3000)
        await think(0.5, 1.5)


async def view_policies(page: Page) -> None:
    await navigate(page, "nav-policies", ["My Policies", "Policies"], "/policies")
    await think()
    await scroll_around(page)


async def request_estimate(page: Page) -> None:
    await navigate(page, "nav-quote", ["Get a Quote", "Quote", "Estimate"], "/quote")
    await think(0.5, 2.0)
    product = random.choice(["auto", "home", "life"])
    await set_value(page, "quote-product", product, ["select[name=product]"])
    await set_value(page, "quote-age", str(random.randint(19, 78)), ["input[name=age]"])
    await set_value(page, "quote-postal", random.choice(POSTAL_CODES), ["input[name=postalCode]"])
    await think(0.3, 1.5)
    if not await click(page, "quote-submit", ["button:has-text('Get estimate')", "button:has-text('Calculate')",
                                              "button[type=submit]"]):
        raise RuntimeError("quote submit not found")
    if not await visible(target(page, "quote-result", [".quote-result"]), timeout=15000):
        raise RuntimeError("no quote result")
    await think()


async def file_claim(page: Page) -> None:
    await navigate(page, "nav-claims", ["Claims", "File a Claim"], "/claims")
    await think(0.5, 2.0)
    policy = target(page, "claim-policy", ["select[name=policyId]"])
    if await visible(policy, timeout=8000) and not await policy.locator("option:not([value=''])").count():
        return  # this customer has no policy yet (they get one once a quote request is accepted)
    await set_value(page, "claim-policy", "", ["select[name=policyId]"])
    await set_value(page, "claim-type", random.choice(["auto", "home", "health"]), ["select[name=claimType]"])
    amount = int(min(max(random.lognormvariate(7.0, 0.9), 100), 25000))
    await set_value(page, "claim-amount", str(amount), ["input[name=amount]"])
    await set_value(page, "claim-description", random.choice(CLAIM_TEXT), ["textarea", "input[name=description]"])
    await think(0.5, 2.0)
    if not await click(page, "claim-submit", ["button:has-text('Submit claim')", "button:has-text('Submit')",
                                              "button[type=submit]"]):
        raise RuntimeError("claim submit not found")
    if not await visible(target(page, "claim-result", [".claim-result"]), timeout=20000):
        raise RuntimeError("no claim result")
    await think()


async def pay_invoice(page: Page) -> None:
    await navigate(page, "nav-billing", ["Billing", "Invoices"], "/billing")
    await visible(target(page, "billing-invoice-list", ["table"]), timeout=10000)
    await think()
    pay = page.get_by_test_id("billing-pay-button")
    if await pay.count() == 0:
        pay = page.locator("button:has-text('Pay')")
    if await pay.count() and random.random() < 0.7:
        await pay.nth(random.randrange(await pay.count())).click()
        await visible(target(page, "billing-result", [".billing-result"]), timeout=20000)
        await think()


async def portal_journey(page: Page, customer: Customer) -> None:
    await goto(page, TARGET_BASE_URL + "/")
    await think()
    if not await step("portal.login", login(page, customer)):
        return
    await step("portal.policies", view_policies(page))
    if random.random() < 0.6:
        await step("portal.quote", request_estimate(page))
    if random.random() < 0.6:
        await step("portal.claim", file_claim(page))
    if random.random() < 0.6:
        await step("portal.billing", pay_invoice(page))
    if random.random() < 0.4:
        await step("portal.profile", navigate(page, "nav-profile", ["My Profile", "Profile"], "/profile"))
        await think()
    await step("portal.home", navigate(page, "nav-home", ["Home"], "/"))


async def anonymous_journey(page: Page, _: None = None) -> None:
    await goto(page, TARGET_BASE_URL + "/")
    await think(2, 6)
    await scroll_around(page)
    for _ in range(random.choice([1, 1, 2, 3])):
        await step("anonymous.estimate", request_estimate(page))
    if random.random() < 0.3:  # looks at the login page, then leaves
        await step("anonymous.login_page", goto(page, TARGET_BASE_URL + "/login"))
        await think()


async def agent_console_journey(page: Page, agent: Staff) -> None:
    await goto(page, AGENT_CONSOLE_URL + "/")
    await think()
    await staff_sign_in(page, AGENT_CONSOLE_URL, agent)
    if page.url.rstrip("/") != AGENT_CONSOLE_URL:
        await goto(page, AGENT_CONSOLE_URL + "/")
    rows = target(page, "customer-row", ["table tbody tr", "a[href*='/customers/']"])
    for _ in range(random.randint(1, 4)):
        if random.random() < 0.6:
            await step("agent.search", set_value(page, "customer-search", random.choice(SEARCH_TERMS),
                                                 ["input[placeholder*='Search' i]", "input[type=search]"]))
            await think(1, 3)
        all_rows = page.get_by_test_id("customer-row")
        if await all_rows.count() == 0:
            all_rows = page.locator("table tbody tr, a[href*='/customers/']")
        if not await visible(rows, timeout=8000) or await all_rows.count() == 0:
            break
        await step("agent.open_customer", all_rows.nth(random.randrange(min(await all_rows.count(), 10))).click())
        await think(2, 6)
        await scroll_around(page)
        if random.random() < 0.5:
            await step("agent.back", page.go_back(wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS))
            await think(1, 3)
        else:
            await step("agent.home", goto(page, AGENT_CONSOLE_URL + "/"))
    await step("agent.sign_out", staff_sign_out(page))


async def underwriter_menu(page: Page, text: str, path: str) -> None:
    """Use the Semantic UI menu like a user; fall back to the URL."""
    item = page.locator(".ui.menu .item").filter(has_text=text).first
    clicked = False
    if await visible(item, timeout=4000):
        try:
            await item.click(timeout=5000)
            clicked = True
        except Exception:  # noqa: BLE001 - e.g. mid-navigation re-render; use the URL instead
            pass
    if not clicked:
        await goto(page, UNDERWRITER_CONSOLE_URL + path)
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass


def row_buttons(page: Page, label: str) -> Locator:
    return page.locator(":is(a, button):has-text('%s')" % label)


async def open_details(page: Page, name: str, back_text: str, back_path: str, label: str = "Show Details") -> None:
    """Open one row's detail button (from the first 10 rows), read it, then return via the menu."""
    buttons = row_buttons(page, label)
    if not await visible(buttons.first, timeout=8000):
        raise RuntimeError("no %s rows" % name)
    await buttons.nth(random.randrange(min(await buttons.count(), 10))).click()
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    await think(2, 6)
    await scroll_around(page)
    if random.random() < 0.5:
        await page.go_back(wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    else:
        await underwriter_menu(page, back_text, back_path)
    await think(1, 3)


async def underwriter_policies(page: Page) -> None:
    await underwriter_menu(page, "Policies", "/")
    await think()
    await scroll_around(page)
    for _ in range(random.choice([0, 1, 1, 2])):
        await step("underwriter.policy_detail", open_details(page, "policy", "Policies", "/"))


async def underwriter_quote_requests(page: Page) -> None:
    await underwriter_menu(page, "Insurance Quote Requests", "/insurance-quote-requests")
    await think()
    if random.random() < 0.7:
        await step("underwriter.quote_request_detail",
                   open_details(page, "quote request", "Insurance Quote Requests", "/insurance-quote-requests"))


async def underwriter_customers(page: Page) -> None:
    await underwriter_menu(page, "Customers", "/customers")
    await think()
    if random.random() < 0.6:
        search = page.locator("input[placeholder*='Search' i]").first
        if await visible(search, timeout=4000):
            await search.click()
            await search.fill("")
            await search.press_sequentially(random.choice(SEARCH_TERMS), delay=random.randint(40, 120))
            await search.press("Enter")
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            await think(1, 3)
    # The customer list's row button is "Manage Policy". A search can match no one: then just move on.
    if random.random() < 0.6 and await visible(row_buttons(page, "Manage Policy").first, timeout=5000):
        await step("underwriter.customer_detail",
                   open_details(page, "customer", "Customers", "/customers", label="Manage Policy"))


async def underwriter_journey(page: Page, underwriter: Staff) -> None:
    """Read-only: an underwriter reviewing the book. Nothing is created or changed."""
    await goto(page, UNDERWRITER_CONSOLE_URL + "/")
    await think()
    await staff_sign_in(page, UNDERWRITER_CONSOLE_URL, underwriter)
    sections = [("underwriter.policies", underwriter_policies),
                ("underwriter.quote_requests", underwriter_quote_requests),
                ("underwriter.customers", underwriter_customers)]
    random.shuffle(sections)
    for name, section in sections[:random.randint(2, 3)]:
        await step(name, section(page))
    await step("underwriter.sign_out", staff_sign_out(page))


JOURNEYS: Dict[str, Callable[[Page, Any], Awaitable[None]]] = {
    "portal": portal_journey,
    "anonymous": anonymous_journey,
    "agent_console": agent_console_journey,
    "underwriter": underwriter_journey,
}


# ------------------------------------------------------------------------------------------------
# Workers
# ------------------------------------------------------------------------------------------------
def pick_user(journey: str) -> "tuple[Any, Optional[str]]":
    """The person behind a session and their persona key (None for anonymous visitors)."""
    if journey == "portal":
        customer = CUSTOMERS.pick()
        return customer, "customer:" + customer.email
    if journey == "agent_console":
        agent = AGENT_POPULATION.pick()
        return agent, "agent:" + agent.email
    if journey == "underwriter":
        underwriter = UNDERWRITER_POPULATION.pick()
        return underwriter, "underwriter:" + underwriter.email
    return None, None


async def run_session(manager: BrowserManager, playwright: Playwright, worker: int) -> None:
    names: List[str] = list(JOURNEY_WEIGHTS)
    journey = random.choices(names, weights=[JOURNEY_WEIGHTS[n] for n in names])[0]
    user, persona = pick_user(journey)
    context: Optional[BrowserContext] = None
    started = time.monotonic()
    try:
        browser = await manager.get()
        context = await new_context(browser, playwright, persona)
        context.set_default_timeout(ELEMENT_TIMEOUT_MS)
        context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        page = await context.new_page()
        page.on("pageerror", lambda err: log.debug("page error: %s", err))
        await asyncio.wait_for(JOURNEYS[journey](page, user), timeout=JOURNEY_TIMEOUT_SECONDS)
        await save_state(context, persona)
        STATS.ok[journey] += 1
        STATS.users[persona or "anonymous"] += 1
        STATS.last_success = time.monotonic()
        log.debug("worker %d: %s journey done in %.1fs", worker, journey, time.monotonic() - started)
    except Exception as exc:  # noqa: BLE001 - keep going no matter what
        STATS.failed[journey] += 1
        log.warning("worker %d: %s journey failed after %.1fs: %s", worker, journey, time.monotonic() - started,
                    (str(exc).splitlines() or [repr(exc)])[0][:200])
        if _is_browser_crash(exc) or (manager.browser is not None and not manager.browser.is_connected()):
            await manager.restart("crash during %s journey" % journey)
    finally:
        if context is not None:
            try:
                await asyncio.wait_for(context.close(), timeout=15)
            except Exception:  # noqa: BLE001
                pass


async def worker_loop(manager: BrowserManager, playwright: Playwright, worker: int) -> None:
    await asyncio.sleep(worker * random.uniform(1, 3))  # stagger the workers
    while True:
        try:
            await run_session(manager, playwright, worker)
        except Exception as exc:  # noqa: BLE001
            log.error("worker %d: unexpected error: %r", worker, exc)
            await asyncio.sleep(5)
        await asyncio.sleep(max(0.0, BROWSER_PAUSE_SECONDS * random.uniform(0.5, 1.5)))


async def heartbeat(manager: BrowserManager) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            log.info(
                "heartbeat uptime=%.0fm ok=%s failed=%s step_errors=%s browser_restarts=%d distinct_users=%d "
                "top_users=%s connected=%s",
                (time.monotonic() - STATS.started) / 60.0, dict(STATS.ok), dict(STATS.failed),
                dict(STATS.step_errors.most_common(5)), STATS.browser_restarts, len(STATS.users) - ("anonymous" in STATS.users),
                [u for u, _ in STATS.users.most_common(4) if u != "anonymous"][:3],
                bool(manager.browser and manager.browser.is_connected()),
            )
            if time.monotonic() - STATS.last_success > WATCHDOG_SECONDS:
                STATS.last_success = time.monotonic()
                await manager.restart("no successful session for %.0fs" % WATCHDOG_SECONDS)
        except Exception as exc:  # noqa: BLE001
            log.warning("heartbeat failed: %r", exc)


async def main() -> None:
    log.info(
        "browser traffic starting: portal=%s agent=%s underwriter=%s concurrency=%d pause=%.1fs headless=%s weights=%s "
        "customers=%d agents=%d underwriters=%d persist_state=%s",
        TARGET_BASE_URL, AGENT_CONSOLE_URL, UNDERWRITER_CONSOLE_URL, BROWSER_CONCURRENCY, BROWSER_PAUSE_SECONDS, BROWSER_HEADLESS,
        JOURNEY_WEIGHTS, len(CUSTOMERS.members), len(AGENT_POPULATION.members), len(UNDERWRITER_POPULATION.members),
        PERSIST_BROWSER_STATE,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    while not stop.is_set():
        try:
            async with async_playwright() as playwright:
                manager = BrowserManager(playwright)
                tasks = [asyncio.create_task(worker_loop(manager, playwright, i)) for i in range(BROWSER_CONCURRENCY)]
                tasks.append(asyncio.create_task(heartbeat(manager)))
                await stop.wait()
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await manager.close()
        except Exception as exc:  # noqa: BLE001 - Playwright driver died: start over
            log.error("playwright driver failed: %r; restarting in 10s", exc)
            await asyncio.sleep(10)
    log.info("browser traffic stopped")


if __name__ == "__main__":
    asyncio.run(main())
