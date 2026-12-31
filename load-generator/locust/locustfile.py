"""Always-on API traffic for the Lakeside Mutual Dynatrace demo.

All traffic goes through the web-gateway (docs/ARCHITECTURE.md §2):
  /api/self-service/...         -> customer-self-service-backend (prefix stripped)
  /api/policy/...               -> policy-management-backend     (prefix stripped)
  /api/customer-management/...  -> customer-management-backend   (prefix stripped)
  /api/quotes, /api/claims, /api/invoices, /api/payments -> new services (path unchanged)

User classes:
  CustomerPortalUser (heaviest) - estimates, login/signup, profile, policies, quote requests, claims, invoices.
                                  Customers come back later (return visits) to accept or decline a quote, or never
                                  (the quote expires), and to pay manual premium invoices (autopay is collected by
                                  billing-service).
                                  Logs in as one of the seeded customers from demo_users.py (skewed), or signs up.
  CallCenterAgent               - customer search/list/details, interaction logs, notifications
  Underwriter                   - policy-management policies, customers, quote requests

Load shape: LOAD_SHAPE=diurnal (default; 24h sine between MIN_USERS and MAX_USERS plus jitter) or constant.
The test never stops by itself, and a summary is logged every SUMMARY_INTERVAL_SECONDS.
"""
from __future__ import annotations

import logging
import math
import os
import random
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import heapq
import re

import gevent
from locust import HttpUser, LoadTestShape, between, events, task
from locust.runners import WorkerRunner

from demo_users import CUSTOMERS

log = logging.getLogger("loadgen")


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(_env(name, str(default))))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


TARGET_BASE_URL = _env("TARGET_BASE_URL", "http://web-gateway:8000").rstrip("/")
LOAD_SHAPE = _env("LOAD_SHAPE", "diurnal").lower()
MIN_USERS = _env_int("MIN_USERS", 5)
MAX_USERS = _env_int("MAX_USERS", 25)
LOCUST_USERS = _env_int("LOCUST_USERS", 10)
LOCUST_SPAWN_RATE = _env_float("LOCUST_SPAWN_RATE", 2)
DIURNAL_PERIOD_HOURS = _env_float("DIURNAL_PERIOD_HOURS", 24)
DIURNAL_PEAK_HOUR_UTC = _env_float("DIURNAL_PEAK_HOUR_UTC", 15)
JITTER_PCT = _env_float("JITTER_PCT", 10)
SUMMARY_INTERVAL_SECONDS = _env_int("SUMMARY_INTERVAL_SECONDS", 60)
SIGNUP_RATIO = _env_float("SIGNUP_RATIO", 0.4)
SIGNUP_PASSWORD = _env("SIGNUP_PASSWORD", "loadgen-Passw0rd")

# Customer behaviour after a quote (docs/ARCHITECTURE.md §4 flow 2), compressed from days to minutes like the rest
# of the demo. Customers come back later to decide (log-normal delay) or never come back, and the quote expires
# (policy-management-backend QUOTE_VALIDITY_MINUTES, 60 by default).
QUOTE_ACCEPT_SHARE = _env_float("QUOTE_ACCEPT_SHARE", 0.65)
QUOTE_DECLINE_SHARE = _env_float("QUOTE_DECLINE_SHARE", 0.15)  # the rest walk away
QUOTE_DECISION_MEDIAN_SECONDS = _env_float("QUOTE_DECISION_MEDIAN_SECONDS", 480)
QUOTE_DECISION_MAX_SECONDS = _env_float("QUOTE_DECISION_MAX_SECONDS", 2700)
# Premium invoices (billing-service): autopay invoices are collected on the due date by billing-service itself;
# customers who pay manually come back to pay after a log-normal delay (most before the due date, some after the
# reminder) and a few never pay, so their cover is suspended.
INVOICE_NEVER_PAY_SHARE = _env_float("INVOICE_NEVER_PAY_SHARE", 0.05)
INVOICE_PAY_MEDIAN_SECONDS = _env_float("INVOICE_PAY_MEDIAN_SECONDS", 480)
INVOICE_PAY_MAX_SECONDS = _env_float("INVOICE_PAY_MAX_SECONDS", 1680)

SS = "/api/self-service"
PM = "/api/policy"
CM = "/api/customer-management"

# Real Swiss postal codes (customer-core ships the Swiss city list).
CITIES: List[Tuple[str, str]] = [
    ("8640", "Rapperswil"), ("8001", "Zürich"), ("3011", "Bern"), ("4051", "Basel"), ("1201", "Genève"),
    ("6003", "Luzern"), ("9000", "St. Gallen"), ("5630", "Muri"), ("8400", "Winterthur"), ("1003", "Lausanne"),
    ("6900", "Lugano"), ("7000", "Chur"),
]
FIRST_NAMES = ["Anna", "Luca", "Mia", "Noah", "Lea", "Elias", "Sofia", "Leon", "Emma", "David", "Laura", "Jonas",
               "Sara", "Marco", "Nina", "Tim", "Julia", "Felix", "Lena", "Samuel"]
LAST_NAMES = ["Müller", "Meier", "Schmid", "Keller", "Weber", "Huber", "Schneider", "Meyer", "Steiner", "Fischer",
              "Gerber", "Brunner", "Baumann", "Frei", "Zimmermann", "Moser", "Widmer", "Wyss", "Graf", "Roth"]
STREETS = ["Bahnhofstrasse", "Seestrasse", "Hauptstrasse", "Dorfstrasse", "Kirchweg", "Industriestrasse", "Gartenweg"]
INSURANCE_TYPES = ["Car Insurance", "Home Insurance", "Life Insurance", "Health Insurance"]
CLAIM_DESCRIPTIONS = {
    "auto": ["Rear-end collision at traffic light", "Hail damage on roof and bonnet", "Side mirror broken in car park",
             "Windscreen cracked by stone chip"],
    "home": ["Water damage from burst pipe in kitchen", "Burglary, laptop and jewellery stolen",
             "Storm damage to roof tiles", "Fire damage in living room"],
    "life": ["Critical illness benefit claim", "Disability benefit claim after accident"],
    "health": ["Emergency room visit after skiing accident", "Physiotherapy after knee surgery",
               "Dental treatment after fall"],
}
SEARCH_TERMS = ["Max", "Mustermann", "Anna", "Müller", "Rahel", "Robbie", "Meier", "Davenhall", "Lea", "Schmid"]


def claim_type_for(policy_type: str) -> str:
    text = (policy_type or "").lower()
    for key, value in (("car", "auto"), ("auto", "auto"), ("home", "home"), ("house", "home"),
                       ("life", "life"), ("health", "health")):
        if key in text:
            return value
    return random.choice(["auto", "home", "health"])


def lognormal_delay(median: float, sigma: float, low: float, high: float) -> float:
    return min(max(random.lognormvariate(math.log(median), sigma), low), high)


def parse_ts(value: Any) -> Optional[float]:
    """Epoch seconds from an ISO-8601 timestamp such as billing-service's 2026-12-31T10:00:00.123456789Z."""
    if not isinstance(value, str):
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$", value.strip())
    if not m:
        return None
    base = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
    tz = m.group(3) or "Z"
    if tz == "Z":
        offset = 0
    else:
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        offset = sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    frac = float("0." + m.group(2)) if m.group(2) else 0.0
    return base.replace(tzinfo=timezone.utc).timestamp() - offset + frac


class ReturnVisits:
    """Customers who come back later, after the visit that created the quote or invoice has ended.

    Locust sessions last a few minutes, but customers decide on quotes and pay invoices minutes to hours later
    (compressed days). Visits are kept per Locust process in time order and carried out by whichever portal user
    picks them up once they are due. If the process restarts, planned visits are lost: those quotes expire and
    those invoices go to reminders and suspension, as with customers who never come back.
    """

    MAX_PLANNED = 5000

    def __init__(self) -> None:
        self._heap: List[Tuple[float, int, Dict[str, Any]]] = []
        self._seq = 0

    def plan(self, due: float, visit: Dict[str, Any]) -> None:
        if len(self._heap) >= self.MAX_PLANNED:
            return
        self._seq += 1
        heapq.heappush(self._heap, (due, self._seq, visit))

    def take_due(self, limit: int) -> List[Dict[str, Any]]:
        now, out = time.time(), []
        while self._heap and self._heap[0][0] <= now and len(out) < limit:
            out.append(heapq.heappop(self._heap)[2])
        return out

    def __len__(self) -> int:
        return len(self._heap)


RETURN_VISITS = ReturnVisits()


def safe_json(response) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001
        return None


class ApiUser(HttpUser):
    """Shared helpers: every request uses catch_response so business failures are visible."""

    abstract = True
    host = TARGET_BASE_URL

    def call(self, method: str, path: str, name: str, expected=(200, 201, 202, 204),
             headers: Optional[Dict[str, str]] = None, **kwargs) -> Tuple[Optional[int], Any]:
        hdrs = {"Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        try:
            with self.client.request(method, path, name=name, headers=hdrs, catch_response=True, **kwargs) as resp:
                body = safe_json(resp)
                if resp.status_code in expected:
                    resp.success()
                else:
                    snippet = (resp.text or "")[:160].replace("\n", " ")
                    resp.failure("HTTP %s: %s" % (resp.status_code, snippet or resp.reason))
                    if resp.status_code == 401 and path.startswith(SS) and getattr(self, "token", None):
                        # customer-self-service-backend signs JWTs with a key generated at startup, so
                        # every restart logs everyone out. Drop the token; ensure_session() logs in again.
                        self.token = None
                return resp.status_code, body
        except Exception as exc:  # noqa: BLE001 - never let a request error kill the user
            log.debug("request %s %s failed: %r", method, name, exc)
            return None, None


# ------------------------------------------------------------------------------------------------
# Customer portal
# ------------------------------------------------------------------------------------------------
class CustomerPortalUser(ApiUser):
    weight = 6
    wait_time = between(2, 8)

    def on_start(self) -> None:
        self.start_session()

    # -- session ----------------------------------------------------------------------------------
    def start_session(self) -> None:
        self.token: Optional[str] = None
        self.customer_id: Optional[str] = None
        self.customer: Dict[str, Any] = {}
        self.policies: List[Dict[str, Any]] = []
        self.quotes_requested = 0
        self.email: Optional[str] = None
        self.password: Optional[str] = None
        self.tasks_left = random.randint(20, 60)
        # A returning customer: one of the seeded customers, skewed so some come back far more often (demo_users.py).
        self.demo_customer = CUSTOMERS.pick()
        if random.random() < SIGNUP_RATIO:
            if self.signup():
                return
        self.login(self.demo_customer.email, self.demo_customer.password)

    def auth(self) -> Dict[str, str]:
        return {"X-Auth-Token": self.token} if self.token else {}

    def login(self, email: str, password: str) -> bool:
        status, body = self.call("POST", SS + "/auth", "/api/self-service/auth [login]",
                                 json={"email": email, "password": password})
        if status != 200 or not isinstance(body, dict) or not body.get("token"):
            return False
        self.token = body["token"]
        self.email, self.password = email, password
        _, user = self.call("GET", SS + "/user", "/api/self-service/user", headers=self.auth())
        if isinstance(user, dict):
            self.customer_id = user.get("customerId")
        if self.customer_id:
            self.load_profile()
        return True

    def signup(self) -> bool:
        email = "loadgen.%s@example.com" % uuid.uuid4().hex[:12]
        status, _ = self.call("POST", SS + "/auth/signup", "/api/self-service/auth/signup",
                              json={"email": email, "password": SIGNUP_PASSWORD})
        if status != 200 or not self.login(email, SIGNUP_PASSWORD):
            return False
        postal, city = random.choice(CITIES)
        self.call("GET", SS + "/cities/" + postal, "/api/self-service/cities/[postalCode]", headers=self.auth())
        birthday = date(1950, 1, 1) + timedelta(days=random.randint(0, 50 * 365))
        status, body = self.call("POST", SS + "/customers", "/api/self-service/customers [register]",
                                 headers=self.auth(), json={
                                     "firstname": random.choice(FIRST_NAMES),
                                     "lastname": random.choice(LAST_NAMES),
                                     "birthday": birthday.isoformat(),
                                     "streetAddress": "%s %d" % (random.choice(STREETS), random.randint(1, 120)),
                                     "postalCode": postal,
                                     "city": city,
                                     "phoneNumber": "055 %03d %04d" % (random.randint(100, 999), random.randint(0, 9999)),
                                 })
        if status == 200 and isinstance(body, dict):
            self.customer_id = body.get("customerId")
            self.customer = body
        return bool(self.customer_id)

    def load_profile(self) -> None:
        _, body = self.call("GET", SS + "/customers/" + self.customer_id, "/api/self-service/customers/[id]",
                            headers=self.auth())
        if isinstance(body, dict):
            self.customer = body

    def ensure_session(self) -> bool:
        self.tasks_left -= 1
        if self.tasks_left <= 0:
            self.start_session()  # end the "visit" and come back as a new or returning customer
        if not self.token or not self.customer_id:
            if not self.login(self.demo_customer.email, self.demo_customer.password):
                return False
        return bool(self.customer_id)

    # -- tasks ------------------------------------------------------------------------------------
    @task(10)
    def estimate_quote(self) -> None:
        product = random.choice(["auto", "auto", "home", "life"])
        params = {
            "product": product,
            "age": random.randint(18, 80),
            "postalCode": random.choice(CITIES)[0],
            "coverage": random.choice([50000, 100000, 250000, 500000, 1000000]),
        }
        self.call("GET", "/api/quotes/estimate", "/api/quotes/estimate", params=params)

    @task(3)
    def view_profile(self) -> None:
        if not self.ensure_session():
            return
        self.call("GET", SS + "/user", "/api/self-service/user", headers=self.auth())
        self.load_profile()

    @task(4)
    def view_policies(self) -> None:
        if not self.ensure_session():
            return
        _, body = self.call("GET", PM + "/customers/%s/policies" % self.customer_id,
                            "/api/policy/customers/[id]/policies")
        if isinstance(body, list):
            self.policies = body
        if self.policies and random.random() < 0.5:
            policy = random.choice(self.policies)
            self.call("GET", PM + "/policies/" + str(policy.get("policyId")), "/api/policy/policies/[id]")

    @task(2)
    def view_quote_requests(self) -> None:
        if not self.ensure_session():
            return
        _, body = self.call("GET", SS + "/customers/%s/insurance-quote-requests" % self.customer_id,
                            "/api/self-service/customers/[id]/insurance-quote-requests", headers=self.auth())
        if isinstance(body, list) and body and random.random() < 0.5:
            qr = random.choice(body[:5])
            if isinstance(qr, dict) and qr.get("id") is not None:
                self.call("GET", SS + "/insurance-quote-requests/%s" % qr["id"],
                          "/api/self-service/insurance-quote-requests/[id]", headers=self.auth())

    @task(1)
    def request_quote(self) -> None:
        if not self.ensure_session() or self.quotes_requested >= 3:
            return
        c = self.customer
        postal, city = random.choice(CITIES)
        address = {
            "streetAddress": c.get("streetAddress") or "%s %d" % (random.choice(STREETS), random.randint(1, 99)),
            "postalCode": c.get("postalCode") or postal,
            "city": c.get("city") or city,
        }
        payload = {
            "customerInfo": {
                "customerId": self.customer_id,
                "firstname": c.get("firstname") or random.choice(FIRST_NAMES),
                "lastname": c.get("lastname") or random.choice(LAST_NAMES),
                "contactAddress": address,
                "billingAddress": address,
            },
            "insuranceOptions": {
                "startDate": (date.today() + timedelta(days=random.randint(1, 60))).isoformat(),
                "insuranceType": random.choice(INSURANCE_TYPES),
                "deductible": {"amount": random.choice([300, 500, 1000, 1500, 2000, 2500]), "currency": "CHF"},
            },
        }
        status, body = self.call("POST", SS + "/insurance-quote-requests", "/api/self-service/insurance-quote-requests",
                                 headers=self.auth(), json=payload)
        if status == 200 and isinstance(body, dict) and body.get("id") is not None:
            self.quotes_requested += 1
            self.plan_quote_decision(int(body["id"]))

    def plan_quote_decision(self, quote_request_id: int) -> None:
        """The customer comes back later to accept or decline the offer, or never comes back (the quote expires)."""
        r = random.random()
        if r >= QUOTE_ACCEPT_SHARE + QUOTE_DECLINE_SHARE or not self.email or not self.password:
            return  # walks away
        decision = "QUOTE_ACCEPTED" if r < QUOTE_ACCEPT_SHARE else "QUOTE_REJECTED"
        delay = lognormal_delay(QUOTE_DECISION_MEDIAN_SECONDS, 0.75, 60, QUOTE_DECISION_MAX_SECONDS)
        RETURN_VISITS.plan(time.time() + delay, {
            "kind": "quote-decision", "quoteRequestId": quote_request_id, "decision": decision,
            "email": self.email, "password": self.password, "customerId": self.customer_id,
        })

    def plan_invoice_payment(self, customer_id: str, accepted_at: float) -> None:
        """After accepting, the customer pays the first premium invoice later, unless it is on autopay."""
        if random.random() < INVOICE_NEVER_PAY_SHARE:
            return
        delay = lognormal_delay(INVOICE_PAY_MEDIAN_SECONDS, 0.6, 60, INVOICE_PAY_MAX_SECONDS)
        RETURN_VISITS.plan(accepted_at + delay, {
            "kind": "invoice-payment", "customerId": customer_id, "since": accepted_at - 5,
        })

    @task(3)
    def return_visits(self) -> None:
        """Carry out customers' return visits that are due (decide on a quote, pay an invoice)."""
        for visit in RETURN_VISITS.take_due(3):
            if visit["kind"] == "quote-decision":
                self.decide_quote(visit)
            elif visit["kind"] == "invoice-payment":
                self.pay_new_invoice(visit)

    def decide_quote(self, visit: Dict[str, Any]) -> None:
        status, body = self.call("POST", SS + "/auth", "/api/self-service/auth [login]",
                                 json={"email": visit["email"], "password": visit["password"]})
        if status != 200 or not isinstance(body, dict) or not body.get("token"):
            return
        auth = {"X-Auth-Token": body["token"]}
        qid = visit["quoteRequestId"]
        status, body = self.call("GET", SS + "/insurance-quote-requests/%d" % qid,
                                 "/api/self-service/insurance-quote-requests/[id]", headers=auth)
        if status != 200 or self.current_status(body) != "QUOTE_RECEIVED":
            return  # expired, or already answered elsewhere
        status, _ = self.call("PATCH", SS + "/insurance-quote-requests/%d" % qid,
                              "/api/self-service/insurance-quote-requests/[id] [respond]",
                              headers=auth, json={"status": visit["decision"]})
        if status == 200 and visit["decision"] == "QUOTE_ACCEPTED" and visit.get("customerId"):
            self.plan_invoice_payment(visit["customerId"], time.time())

    def pay_new_invoice(self, visit: Dict[str, Any]) -> None:
        """Pay the manual premium invoices opened since the quote was accepted (autopay ones are collected)."""
        _, body = self.call("GET", "/api/invoices", "/api/invoices?customerId=[id]",
                            params={"customerId": visit["customerId"]})
        invoices = body if isinstance(body, list) else []
        for inv in invoices:
            if not isinstance(inv, dict) or inv.get("collectionMethod") != "manual":
                continue
            if str(inv.get("status")) not in ("open", "overdue"):
                continue
            created = parse_ts(inv.get("createdAt"))
            if created is None or created < visit["since"]:
                continue
            # 409: paid on the portal or collected meanwhile
            self.call("POST", "/api/payments", "/api/payments", expected=(200, 201, 409), json={
                "invoiceId": inv.get("id"),
                "customerId": visit["customerId"],
                "amount": float(inv.get("amount") or 0) or None,
                "method": random.choice(["card", "card", "card", "ach"]),
            })

    @task(2)
    def file_claim(self) -> None:
        if not self.ensure_session():
            return
        if not self.policies:
            _, body = self.call("GET", PM + "/customers/%s/policies" % self.customer_id,
                                "/api/policy/customers/[id]/policies")
            self.policies = body if isinstance(body, list) else []
        if not self.policies:
            return
        policy = random.choice(self.policies)
        claim_type = claim_type_for(str(policy.get("policyType", "")))
        # Log-normal amounts: mostly small claims, a long tail of large ones (drives fraud review/reject).
        amount = round(min(max(random.lognormvariate(7.2, 1.0), 80.0), 60000.0), 2)
        status, body = self.call("POST", "/api/claims", "/api/claims", expected=(200, 201), json={
            "customerId": self.customer_id,
            "policyId": policy.get("policyId"),
            "claimType": claim_type,
            "amount": amount,
            "description": random.choice(CLAIM_DESCRIPTIONS[claim_type]),
            "incidentDate": (date.today() - timedelta(days=random.randint(0, 30))).isoformat(),
        })
        if isinstance(body, dict) and body.get("id"):
            gevent.sleep(random.uniform(0.5, 2.0))
            self.call("GET", "/api/claims/" + str(body["id"]), "/api/claims/[id]")
        self.call("GET", "/api/claims", "/api/claims?customerId=[id]", params={"customerId": self.customer_id})

    @task(2)
    def pay_invoice(self) -> None:
        if not self.ensure_session():
            return
        _, body = self.call("GET", "/api/invoices", "/api/invoices?customerId=[id]",
                            params={"customerId": self.customer_id})
        if isinstance(body, list):
            invoices = body
        elif isinstance(body, dict):
            invoices = body.get("invoices") or body.get("items") or []
        else:
            invoices = []
        # Premium invoices are paid on the customer's return visit (return_visits) or collected by autopay, so
        # browsing the billing page only looks at them. Some customers make an ad-hoc payment without an invoice.
        method = random.choice(["card", "card", "card", "ach"])
        if random.random() < 0.3:
            self.call("POST", "/api/payments", "/api/payments [no invoice]", json={
                "customerId": self.customer_id,
                "amount": round(random.uniform(40, 400), 2),
                "method": method,
            })

    @staticmethod
    def current_status(quote_request: Any) -> Optional[str]:
        if not isinstance(quote_request, dict):
            return None
        history = quote_request.get("statusHistory") or []
        if history and isinstance(history[-1], dict):
            return history[-1].get("status")
        return quote_request.get("status")


# ------------------------------------------------------------------------------------------------
# Call-center agent (customer-management-backend)
# ------------------------------------------------------------------------------------------------
class CallCenterAgent(ApiUser):
    weight = 2
    wait_time = between(3, 10)

    def on_start(self) -> None:
        self.customer_ids: List[str] = []

    def remember(self, body: Any) -> None:
        customers = body.get("customers") if isinstance(body, dict) else None
        if isinstance(customers, list):
            for c in customers:
                cid = c.get("customerId") if isinstance(c, dict) else None
                if cid and cid not in self.customer_ids:
                    self.customer_ids.append(cid)
            self.customer_ids = self.customer_ids[-200:]

    def pick_customer(self) -> Optional[str]:
        if not self.customer_ids:
            self.list_customers()
        return random.choice(self.customer_ids) if self.customer_ids else None

    @task(4)
    def list_customers(self) -> None:
        offset = random.choice([0, 0, 0, 10, 20, 30, 40])
        _, body = self.call("GET", CM + "/customers", "/api/customer-management/customers",
                            params={"limit": 10, "offset": offset})
        self.remember(body)

    @task(3)
    def search_customers(self) -> None:
        _, body = self.call("GET", CM + "/customers", "/api/customer-management/customers?filter=[term]",
                            params={"filter": random.choice(SEARCH_TERMS), "limit": 10})
        self.remember(body)

    @task(4)
    def customer_details(self) -> None:
        cid = self.pick_customer()
        if not cid:
            return
        self.call("GET", CM + "/customers/" + cid, "/api/customer-management/customers/[id]")
        _, log_body = self.call("GET", CM + "/interaction-logs/" + cid, "/api/customer-management/interaction-logs/[id]")
        interactions = (log_body or {}).get("interactions") if isinstance(log_body, dict) else None
        if interactions and random.random() < 0.3:
            last = interactions[-1]
            if isinstance(last, dict) and last.get("id") and last.get("id") != log_body.get("lastAcknowledgedInteractionId"):
                self.call("PATCH", CM + "/interaction-logs/" + cid,
                          "/api/customer-management/interaction-logs/[id] [acknowledge]",
                          json={"lastAcknowledgedInteractionId": last["id"]})

    @task(2)
    def notifications(self) -> None:
        self.call("GET", CM + "/notifications", "/api/customer-management/notifications")


# ------------------------------------------------------------------------------------------------
# Underwriter (policy-management-backend)
# ------------------------------------------------------------------------------------------------
class Underwriter(ApiUser):
    weight = 1
    wait_time = between(4, 12)

    def on_start(self) -> None:
        self.policy_ids: List[str] = []
        self.customer_ids: List[str] = []

    @task(4)
    def list_policies(self) -> None:
        params = {"limit": 10, "offset": random.choice([0, 0, 10, 20])}
        if random.random() < 0.5:
            params["expand"] = "customer"
        _, body = self.call("GET", PM + "/policies", "/api/policy/policies", params=params)
        for p in (body or {}).get("policies", []) if isinstance(body, dict) else []:
            if isinstance(p, dict) and p.get("policyId") and p["policyId"] not in self.policy_ids:
                self.policy_ids.append(p["policyId"])
        self.policy_ids = self.policy_ids[-200:]

    @task(4)
    def view_policy(self) -> None:
        if not self.policy_ids:
            return self.list_policies()
        pid = random.choice(self.policy_ids)
        self.call("GET", PM + "/policies/" + pid, "/api/policy/policies/[id]", params={"expand": "customer"},
                  expected=(200,))

    @task(3)
    def list_customers(self) -> None:
        params: Dict[str, Any] = {"limit": 10, "offset": random.choice([0, 0, 10, 20])}
        if random.random() < 0.3:
            params["filter"] = random.choice(SEARCH_TERMS)
        _, body = self.call("GET", PM + "/customers", "/api/policy/customers", params=params)
        for c in (body or {}).get("customers", []) if isinstance(body, dict) else []:
            if isinstance(c, dict) and c.get("customerId") and c["customerId"] not in self.customer_ids:
                self.customer_ids.append(c["customerId"])
        self.customer_ids = self.customer_ids[-200:]

    @task(3)
    def view_customer(self) -> None:
        if not self.customer_ids:
            return self.list_customers()
        cid = random.choice(self.customer_ids)
        self.call("GET", PM + "/customers/" + cid, "/api/policy/customers/[id]")
        self.call("GET", PM + "/customers/%s/policies" % cid, "/api/policy/customers/[id]/policies")

    @task(2)
    def quote_requests(self) -> None:
        _, body = self.call("GET", PM + "/insurance-quote-requests", "/api/policy/insurance-quote-requests")
        if isinstance(body, list) and body:
            qr = random.choice(body[:20])
            if isinstance(qr, dict) and qr.get("id") is not None:
                self.call("GET", PM + "/insurance-quote-requests/%s" % qr["id"],
                          "/api/policy/insurance-quote-requests/[id]")


# ------------------------------------------------------------------------------------------------
# Load shape
# ------------------------------------------------------------------------------------------------
class DemoLoadShape(LoadTestShape):
    """constant: LOCUST_USERS forever. diurnal: 24h sine wave between MIN_USERS and MAX_USERS (+ jitter)."""

    def __init__(self) -> None:
        super().__init__()
        self._jitter_minute = -1
        self._jitter = 0.0

    def diurnal_users(self, now: float) -> int:
        hour = (now % 86400.0) / 3600.0
        phase = 2.0 * math.pi * (hour - DIURNAL_PEAK_HOUR_UTC) / max(DIURNAL_PERIOD_HOURS, 0.01)
        level = (1.0 + math.cos(phase)) / 2.0  # 1.0 at the peak hour, 0.0 twelve hours later
        lo, hi = min(MIN_USERS, MAX_USERS), max(MIN_USERS, MAX_USERS)
        minute = int(now // 60)
        if minute != self._jitter_minute:  # change the jitter once a minute, not every tick
            self._jitter_minute = minute
            self._jitter = random.uniform(-1.0, 1.0) * (JITTER_PCT / 100.0) * max(hi - lo, 1)
        users = lo + (hi - lo) * level + self._jitter
        return int(round(min(max(users, max(lo, 1)), hi + max(1.0, (JITTER_PCT / 100.0) * hi))))

    def tick(self):
        if LOAD_SHAPE == "constant":
            return max(LOCUST_USERS, 1), max(LOCUST_SPAWN_RATE, 0.1)
        users = self.diurnal_users(time.time())
        return users, max(1.0, users / 10.0)


# ------------------------------------------------------------------------------------------------
# Periodic summary
# ------------------------------------------------------------------------------------------------
def _summary_loop(environment) -> None:
    last_requests, last_failures = 0, 0
    while True:
        gevent.sleep(SUMMARY_INTERVAL_SECONDS)
        try:
            runner = environment.runner
            total = runner.stats.total
            req_delta = total.num_requests - last_requests
            fail_delta = total.num_failures - last_failures
            last_requests, last_failures = total.num_requests, total.num_failures
            worst = sorted(
                (e for e in runner.stats.entries.values() if e.num_failures),
                key=lambda e: e.num_failures, reverse=True,
            )[:3]
            log.info(
                "summary shape=%s users=%d last_%ds: requests=%d failures=%d (%.1f%%) rps=%.1f | total: requests=%d "
                "failures=%d avg=%.0fms p95=%.0fms | planned return visits=%d | top failures: %s",
                LOAD_SHAPE, runner.user_count, SUMMARY_INTERVAL_SECONDS, req_delta, fail_delta,
                (100.0 * fail_delta / req_delta) if req_delta else 0.0, req_delta / float(SUMMARY_INTERVAL_SECONDS),
                total.num_requests, total.num_failures, total.avg_response_time,
                total.get_response_time_percentile(0.95) or 0, len(RETURN_VISITS),
                ", ".join("%s %s=%d" % (e.method, e.name, e.num_failures) for e in worst) or "none",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("summary failed: %r", exc)


@events.init.add_listener
def _on_init(environment, **_kwargs) -> None:
    if not isinstance(environment.runner, WorkerRunner):
        gevent.spawn(_summary_loop, environment)
    log.info(
        "load generator target=%s shape=%s users=%s",
        TARGET_BASE_URL, LOAD_SHAPE,
        "%d" % LOCUST_USERS if LOAD_SHAPE == "constant" else "%d-%d (peak %02.0f:00 UTC)" % (
            MIN_USERS, MAX_USERS, DIURNAL_PEAK_HOUR_UTC),
    )


READY_TIMEOUT_SECONDS = int(_env("READY_TIMEOUT_SECONDS", "600"))
_ready_deadline: float | None = None
_ready_done = False


@events.test_start.add_listener
def _wait_for_app(environment, **_kwargs) -> None:
    """Hold the first users back until the app can actually serve a login.

    The Java backends report healthy before their demo users are seeded, so traffic that starts with the
    containers would otherwise record a burst of failed logins (noise in Dynatrace) on every fresh deploy.
    """
    global _ready_deadline, _ready_done
    if isinstance(environment.runner, WorkerRunner) or _ready_done:
        return
    import requests  # bundled with locust

    # Locust kills and re-fires this hook whenever the load shape changes before users spawn (every
    # minute or so with the diurnal jitter), so the deadline is fixed at the first call, not per call.
    if _ready_deadline is None:
        _ready_deadline = time.time() + READY_TIMEOUT_SECONDS
        log.info("waiting up to %ss for a demo login at %s", READY_TIMEOUT_SECONDS, TARGET_BASE_URL)
    last_error = "no attempt yet"
    while time.time() < _ready_deadline:
        try:
            r = requests.post(TARGET_BASE_URL + SS + "/auth", timeout=5,
                              json={"email": CUSTOMERS.members[0].email, "password": CUSTOMERS.members[0].password})
            if r.status_code == 200 and r.json().get("token"):
                log.info("application ready (demo login works); starting load")
                _ready_done = True
                return
            last_error = "HTTP %s" % r.status_code
        except Exception as e:  # noqa: BLE001 - not up yet
            last_error = type(e).__name__
        gevent.sleep(5)
    _ready_done = True
    log.warning("application not ready after %ss (last: %s); starting load anyway",
                READY_TIMEOUT_SECONDS, last_error)
