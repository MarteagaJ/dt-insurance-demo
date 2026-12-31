#!/usr/bin/env python3
"""End-to-end smoke test for a running Lakeside Mutual deployment (stdlib only).

Exercises the main business flows through the web-gateway and checks that the
problem-pattern flags and the load generator work. Works against Docker Compose
(defaults) or any deployment:

    python3 scripts/smoke_test.py
    GATEWAY=http://<lb-host> FLAGS_URL=http://<lb-host>:8083 LOCUST_URL=http://<lb-host>:8089 python3 scripts/smoke_test.py

Claims are paid in scheduled payment runs (every 15 minutes by default). Against a deployment with short runs
(CLAIMS_PAYMENT_RUN_INTERVAL_SECONDS=10 in Compose, as CI does), set SMOKE_PAYOUT_WAIT_SECONDS=60 to check the payout too.
Autopay premium invoices are charged in collection runs from their due date on (15 minutes after issue, runs every
5 minutes by default). With INVOICE_DUE_SECONDS=20 and COLLECTION_RUN_INTERVAL_SECONDS=10 (CI), set
SMOKE_COLLECTION_WAIT_SECONDS=90 to check the collection; otherwise an autopay invoice is paid by hand.

Exit code 0 = all checks passed.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

GATEWAY = os.environ.get("GATEWAY", "http://localhost:8000").rstrip("/")
AGENT_URL = os.environ.get("AGENT_URL", "http://localhost:8001").rstrip("/")
UNDERWRITER_URL = os.environ.get("UNDERWRITER_URL", "http://localhost:8002").rstrip("/")
FLAGS_URL = os.environ.get("FLAGS_URL", "http://localhost:8003").rstrip("/")
LOCUST_URL = os.environ.get("LOCUST_URL", "http://localhost:8089").rstrip("/")
STARTUP_TIMEOUT = int(os.environ.get("STARTUP_TIMEOUT", "600"))
LOAD_WARMUP = int(os.environ.get("LOAD_WARMUP", "120"))

failures: list[str] = []


def req(method: str, url: str, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except Exception as e:  # connection refused, timeout, ...
        return 0, str(e)
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode(errors="replace")


def check(name: str, ok: bool, detail="") -> bool:
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -> %s" % str(detail)[:300]))
    if not ok:
        failures.append(name)
    return ok


def wait_for(name: str, url: str, timeout: int, ok=lambda s, b: s == 200) -> bool:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = req("GET", url, timeout=10)
        if ok(*last):
            return check("ready: " + name, True)
        time.sleep(5)
    return check("ready: " + name, False, last)


def poll(fn, timeout: int, interval: float = 3):
    deadline = time.time() + timeout
    result = None
    while time.time() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(interval)
    return result


def items(body, *keys):
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for k in keys:
            if isinstance(body.get(k), list):
                return body[k]
    return []


def main() -> int:
    print("== Startup")
    for name, url in [("portal gateway", GATEWAY + "/health"), ("agent gateway", AGENT_URL + "/health"),
                      ("underwriter gateway", UNDERWRITER_URL + "/health"), ("flag panel", FLAGS_URL + "/health")]:
        wait_for(name, url, STARTUP_TIMEOUT)
    for name, path in [("customer-self-service-backend", "/api/self-service/actuator/health"),
                       ("policy-management-backend", "/api/policy/actuator/health"),
                       ("customer-management-backend", "/api/customer-management/actuator/health")]:
        wait_for(name, GATEWAY + path, STARTUP_TIMEOUT, ok=lambda s, b: s == 200 and "UP" in json.dumps(b))
    if failures:
        return 1

    print("== Frontends")
    for name, url in [("customer portal", GATEWAY + "/"), ("agent console", AGENT_URL + "/"),
                      ("underwriter console", UNDERWRITER_URL + "/"), ("flag control panel", FLAGS_URL + "/")]:
        s, b = req("GET", url, headers={"Accept": "text/html"})
        check(name + " serves HTML", s == 200 and "<html" in str(b).lower(), s)

    print("== Host-based routing on the portal port")
    titles = {}
    for name, url in [("portal", GATEWAY), ("agents", AGENT_URL), ("underwriting", UNDERWRITER_URL), ("control", FLAGS_URL)]:
        s, b = req("GET", url + "/", headers={"Accept": "text/html"})
        m = re.search(r"<title>(.*?)</title>", str(b), re.S)
        titles[name] = m.group(1).strip() if m else None
    for name in ["agents", "underwriting", "control"]:
        s, b = req("GET", GATEWAY + "/", headers={"Accept": "text/html", "Host": "%s.smoke.test" % name})
        m = re.search(r"<title>(.*?)</title>", str(b), re.S)
        check("Host %s.* on the portal port serves the %s app" % (name, name),
              s == 200 and m is not None and m.group(1).strip() == titles[name] != titles["portal"], (s, m and m.group(1)))

    print("== Instant estimate (quote-rating-service)")
    s, b = req("GET", GATEWAY + "/api/quotes/estimate?product=auto&age=35&postalCode=8640&coverage=50000")
    check("estimate returns a premium", s == 200 and isinstance(b, dict) and float(b.get("monthlyPremium", 0)) > 0, (s, b))

    print("== Customer sign-up and login (customer-self-service-backend)")
    # The smoke test uses its own new customer so the load generator (which shares the demo user)
    # cannot race it for invoices, quotes or policies.
    s, b = req("POST", GATEWAY + "/api/self-service/auth", {"email": "admin@example.com", "password": "1password"})
    check("demo user login", s == 200 and isinstance(b, dict) and bool(b.get("token")), (s, b))
    email, password = "smoke.%d@example.com" % int(time.time() * 1000), "Smoke-test-1"
    s, b = req("POST", GATEWAY + "/api/self-service/auth/signup", {"email": email, "password": password})
    if not check("sign up", s == 200, (s, b)):
        return 1
    s, b = req("POST", GATEWAY + "/api/self-service/auth", {"email": email, "password": password})
    token = b.get("token") if isinstance(b, dict) else None
    if not check("login", s == 200 and bool(token), (s, b)):
        return 1
    auth = {"X-Auth-Token": token}
    s, b = req("POST", GATEWAY + "/api/self-service/customers", {
        "firstname": "Sam", "lastname": "Smoketest", "birthday": "1988-04-12",
        "streetAddress": "Oberseestrasse 10", "postalCode": "8640", "city": "Rapperswil",
        "phoneNumber": "055 222 4111"}, headers=auth)
    customer_id = b.get("customerId") if isinstance(b, dict) else None
    if not check("customer registration (via customer-core)", s == 200 and bool(customer_id), (s, b)):
        return 1
    s, b = req("GET", GATEWAY + "/api/self-service/user", headers=auth)
    check("current user linked to the new customer", s == 200 and isinstance(b, dict) and b.get("customerId") == customer_id, (s, b))
    s, cust = req("GET", GATEWAY + "/api/self-service/customers/%s" % customer_id, headers=auth)
    check("customer profile (via customer-core)", s == 200 and isinstance(cust, dict), (s, cust))
    cust = cust if isinstance(cust, dict) else {}

    def policies():
        s, b = req("GET", GATEWAY + "/api/policy/customers/%s/policies" % customer_id)
        return items(b, "policies") if s == 200 else []

    before = len(policies())

    print("== Quote -> policy -> invoice (JMS, quote-rating, billing)")
    address = {"streetAddress": cust.get("streetAddress") or "Oberseestrasse 10",
               "postalCode": cust.get("postalCode") or "8640", "city": cust.get("city") or "Rapperswil"}
    s, qr = req("POST", GATEWAY + "/api/self-service/insurance-quote-requests", {
        "customerInfo": {"customerId": customer_id, "firstname": cust.get("firstname") or "Max",
                         "lastname": cust.get("lastname") or "Mustermann",
                         "contactAddress": address, "billingAddress": address},
        "insuranceOptions": {"startDate": (date.today() + timedelta(days=7)).isoformat(),
                             "insuranceType": "Car Insurance",
                             "deductible": {"amount": 1000, "currency": "CHF"}},
    }, headers=auth)
    qid = qr.get("id") if isinstance(qr, dict) else None
    if check("quote request submitted", s == 200 and qid is not None, (s, qr)):
        def received():
            s, b = req("GET", GATEWAY + "/api/self-service/insurance-quote-requests/%s" % qid, headers=auth)
            hist = b.get("statusHistory") if isinstance(b, dict) else None
            return hist and hist[-1].get("status") == "QUOTE_RECEIVED"
        if check("quote auto-priced via quote-rating-service", bool(poll(received, 90)), "no QUOTE_RECEIVED within 90s"):
            s, b = req("PATCH", GATEWAY + "/api/self-service/insurance-quote-requests/%s" % qid,
                       {"status": "QUOTE_ACCEPTED"}, headers=auth)
            check("quote accepted", s == 200, (s, b))
            check("policy created", bool(poll(lambda: len(policies()) > before, 90)), "policy count did not grow")

    def invoices():
        s, b = req("GET", GATEWAY + "/api/invoices?customerId=%s" % customer_id)
        return items(b, "invoices") if s == 200 else []

    inv = poll(invoices, 60)
    check("invoice opened in billing-service", bool(inv), "no invoices for customer")

    print("== Claim (claims -> policy -> fraud -> billing -> gateway)")
    pols = policies()
    claim_body = None
    if check("customer has a policy to claim against", bool(pols), pols):
        claim_body = {"customerId": customer_id, "policyId": pols[0].get("policyId"), "claimType": "auto",
                      "amount": 450.0, "description": "Rear bumper damage in parking lot",
                      "incidentDate": (date.today() - timedelta(days=2)).isoformat()}
        s, b = req("POST", GATEWAY + "/api/claims", claim_body)
        status = b.get("status") if isinstance(b, dict) else None
        check("claim filed", s in (200, 201) and bool(b.get("id") if isinstance(b, dict) else None), (s, b))
        check("claim decided with all downstreams reachable (not 'pending')",
              status in ("approved", "review", "rejected"), (status, b))
        if status == "approved":
            check("approved claim scheduled for the next payment run",
                  b.get("payoutStatus") == "scheduled" and bool(b.get("payoutScheduledAt")), b)
            # Payouts happen in payment runs (claims-service PAYMENT_RUN_INTERVAL_SECONDS, 15 minutes by default).
            # Set SMOKE_PAYOUT_WAIT_SECONDS against a deployment with short runs to wait for the payout too.
            wait = float(os.getenv("SMOKE_PAYOUT_WAIT_SECONDS", "0") or 0)
            if wait > 0:
                deadline, claim = time.time() + wait, b
                while time.time() < deadline and claim.get("status") != "paid":
                    time.sleep(2)
                    s, got = req("GET", GATEWAY + "/api/claims/" + str(b.get("id")))
                    claim = got if s == 200 and isinstance(got, dict) else claim
                check("claim paid in a payment run (billing -> gateway)",
                      claim.get("status") == "paid" and bool(claim.get("payoutId")), claim)

    print("== Premium payment (billing -> payment gateway)")
    newest = (inv or [None])[0]  # newest first: the invoice of the policy issued above
    if check("the new invoice has a due date and a collection method",
             isinstance(newest, dict) and bool(newest.get("dueDate"))
             and newest.get("collectionMethod") in ("autopay", "manual"), newest):
        wait = float(os.getenv("SMOKE_COLLECTION_WAIT_SECONDS", "0") or 0)
        if newest.get("collectionMethod") == "autopay" and wait > 0:
            deadline, cur = time.time() + wait, newest
            while time.time() < deadline and cur.get("status") != "paid":
                time.sleep(2)
                cur = next((x for x in invoices() if x.get("id") == newest.get("id")), cur)
            check("autopay invoice collected in a collection run (billing -> gateway)", cur.get("status") == "paid", cur)
        else:
            s, b = req("POST", GATEWAY + "/api/payments", {"invoiceId": newest.get("id"),
                                                         "customerId": customer_id, "amount": newest.get("amount"),
                                                         "method": "card"})
            check("payment succeeded", s in (200, 201), (s, b))

    print("== Agent and underwriter APIs")
    s, b = req("GET", GATEWAY + "/api/customer-management/customers?limit=5")
    check("customer-management lists customers", s == 200, (s, b))
    s, b = req("GET", GATEWAY + "/api/policy/policies?limit=5&offset=0&expand=customer")
    check("policy-management lists policies with customers (DB pagination)", s == 200, (s, b))
    s, b = req("GET", GATEWAY + "/api/policy/policies?limit=10&offset=100000&expand=customer")
    check("policy-management handles an empty page", s == 200, (s, b))

    print("== Feature flags")
    s, b = req("GET", FLAGS_URL + "/api/flags")
    check("13 flags available", s == 200 and len(items(b, "flags")) == 13, (s, b))
    s, _ = req("PUT", GATEWAY + "/api/flags/claims.errorRate", {"enabled": True})
    check("flag writes blocked on the customer port", s in (403, 405), s)
    if claim_body:
        s, b = req("PUT", FLAGS_URL + "/api/flags/claims.errorRate", {"enabled": True, "params": {"percent": 100}})
        check("enable claims.errorRate", s == 200, (s, b))
        time.sleep(12)
        s, _ = req("POST", GATEWAY + "/api/claims", claim_body)
        check("claims-service fails while the flag is on", s >= 500, s)
        req("POST", FLAGS_URL + "/api/flags/reset")
        time.sleep(12)
        s, _ = req("POST", GATEWAY + "/api/claims", claim_body)
        check("claims-service recovers after reset", s in (200, 201), s)

    if LOAD_WARMUP > 0:
        print("== Load generator (after %ss warm-up)" % LOAD_WARMUP)
        time.sleep(LOAD_WARMUP)
        s, b = req("GET", LOCUST_URL + "/stats/requests")
        if check("locust stats reachable", s == 200 and isinstance(b, dict), (s, b)):
            stats = b.get("stats", [])
            total = next((x for x in stats if x.get("name") == "Aggregated"), {})
            n, f = total.get("num_requests", 0), total.get("num_failures", 0)
            print("        locust: %s requests, %s failures, %s users" % (n, f, b.get("user_count")))
            check("locust is generating traffic", n >= 100, n)
            check("locust failure ratio below 10%", n > 0 and f / n < 0.10, "%s/%s" % (f, n))
            for x in sorted(stats, key=lambda x: -x.get("num_failures", 0))[:5]:
                if x.get("num_failures"):
                    print("        top failures: %s %s -> %s" % (x.get("method"), x.get("name"), x.get("num_failures")))

    print("\n%s" % ("ALL CHECKS PASSED" if not failures else "%d FAILED: %s" % (len(failures), ", ".join(failures))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
