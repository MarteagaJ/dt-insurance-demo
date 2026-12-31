"""claims-service: first notice of loss -> fraud scoring -> decision -> payout (ARCHITECTURE.md §4.3).

The request records and decides the claim. Referral to an adjuster and the payout happen later, in the claim
lifecycle task, on a realistic clock (config.py "Claim lifecycle")."""
from __future__ import annotations

import asyncio
import logging
import math
import random
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, Field, field_validator

from . import config, telemetry

telemetry.setup_logging()
EXPORT_CONFIG = telemetry.setup_telemetry()

from . import db  # noqa: E402  (after telemetry so engine creation is logged in the right format)
from .flags import flags  # noqa: E402

log = logging.getLogger("claims")
tracer = telemetry.tracer

FLAG_ERROR_RATE = "claims.errorRate"
FLAG_SLOW_DOCS = "claims.slowDocumentProcessing"
CLAIM_TYPES = ("auto", "home", "life", "health")
_TYPE_ALIASES = {"car": "auto", "vehicle": "auto", "motor": "auto", "property": "home", "household": "home"}

# -- metrics ------------------------------------------------------------------------------------
claims_submitted = telemetry.meter.create_counter(
    "claims.submitted", unit="{claim}", description="Claims submitted, by claim type and decision"
)
claims_amount = telemetry.meter.create_histogram(
    "claims.amount", unit="{" + config.CLAIMS_CURRENCY + "}", description="Claimed amount"
)
claims_duration = telemetry.meter.create_histogram(
    "claims.processing.duration", unit="ms", description="End-to-end claim processing time"
)


class ClaimRequest(BaseModel):
    customerId: str = Field(min_length=1, max_length=64)
    policyId: str = Field(min_length=1, max_length=64)
    claimType: str
    amount: float = Field(gt=0)
    description: str = ""
    incidentDate: Optional[str] = None

    @field_validator("claimType")
    @classmethod
    def _normalize_type(cls, value: str) -> str:
        value = (value or "").strip().lower()
        value = _TYPE_ALIASES.get(value, value)
        if value not in CLAIM_TYPES:
            raise ValueError("claimType must be one of " + "|".join(CLAIM_TYPES))
        return value


class ClaimProcessingError(RuntimeError):
    """Injected failure (claims.errorRate problem pattern)."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(timeout=config.DOWNSTREAM_TIMEOUT_SECONDS)
    threading.Thread(target=db.init_db, name="db-init", daemon=True).start()
    flags.start()
    lifecycle = asyncio.create_task(_lifecycle_loop(app.state.http), name="claim-lifecycle")
    log.info(
        "claims-service %s starting on port %d (db=%s, flags=%s)",
        config.APP_VERSION,
        config.PORT,
        db.describe_engine(),
        config.FLAG_SERVICE_URL,
    )
    try:
        yield
    finally:
        lifecycle.cancel()
        try:
            await lifecycle
        except asyncio.CancelledError:
            pass
        await flags.stop()
        await app.state.http.aclose()
        telemetry.shutdown_telemetry()


app = FastAPI(title="claims-service", version=config.APP_VERSION, lifespan=lifespan)
telemetry.instrument_app(app, db.engine)


# -- helpers -------------------------------------------------------------------------------------
def _new_claim_id() -> str:
    return "CLM-" + uuid.uuid4().hex[:12].upper()


def _mark_flag(key: str, *spans: trace.Span) -> None:
    for span in spans:
        span.set_attribute("feature_flag.key", key)


async def _verify_policy(http: httpx.AsyncClient, policy_id: str, customer_id: str) -> Tuple[Optional[bool], Dict]:
    """True = verified, False = policy does not exist, None = could not verify (degraded)."""
    url = "%s/policies/%s" % (config.POLICYMANAGEMENT_BASEURL, quote(policy_id, safe=""))
    try:
        resp = await http.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        log.warning("policy verification unavailable: %r", exc, extra={"policy.id": policy_id})
        return None, {}
    if resp.status_code in (400, 404):
        return False, {}
    if resp.status_code >= 300:
        log.warning("policy verification returned HTTP %d", resp.status_code, extra={"policy.id": policy_id})
        return None, {}
    try:
        policy = resp.json()
    except ValueError:
        return None, {}
    owner = policy.get("customer")
    if isinstance(owner, dict):
        owner = owner.get("customerId")
    if owner and str(owner) != customer_id:
        trace.get_current_span().set_attribute("policy.customer_mismatch", True)
        log.warning("policy %s belongs to customer %s, not %s", policy_id, owner, customer_id)
    return True, policy


async def _process_documents(claim_id: str, *request_spans: trace.Span) -> None:
    with tracer.start_as_current_span("claims.document_processing") as span:
        span.set_attribute("claim.id", claim_id)
        delay = random.uniform(0.005, 0.03)
        if flags.get(FLAG_SLOW_DOCS):
            delay_ms = flags.param(FLAG_SLOW_DOCS, "delayMs", 3000)
            _mark_flag(FLAG_SLOW_DOCS, span, *request_spans)
            span.set_attribute("claims.document_processing.delay_ms", delay_ms)
            log.warning(
                "problem pattern %s active: document processing delayed %.0f ms",
                FLAG_SLOW_DOCS,
                delay_ms,
                extra={"feature_flag.key": FLAG_SLOW_DOCS, "claim.id": claim_id},
            )
            delay += delay_ms / 1000.0
        await asyncio.sleep(delay)


async def _score_fraud(http: httpx.AsyncClient, claim_id: str, req: ClaimRequest) -> Optional[Dict[str, Any]]:
    body = {
        "claimId": claim_id,
        "customerId": req.customerId,
        "policyId": req.policyId,
        "claimType": req.claimType,
        "amount": req.amount,
        "description": req.description,
    }
    try:
        resp = await http.post(config.FRAUD_SERVICE_URL + "/api/fraud/score", json=body)
        if resp.status_code >= 300:
            log.warning("fraud scoring returned HTTP %d", resp.status_code, extra={"claim.id": claim_id})
            return None
        result = resp.json()
        result["score"] = float(result.get("score"))
        return result
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        log.warning("fraud scoring unavailable: %r", exc, extra={"claim.id": claim_id})
        return None


async def _request_payout(http: httpx.AsyncClient, claim: "db.Claim") -> Tuple[bool, Optional[str], str]:
    body = {"claimId": claim.id, "customerId": claim.customer_id, "amount": claim.amount}
    try:
        resp = await http.post(config.BILLING_SERVICE_URL + "/api/payouts", json=body)
    except httpx.HTTPError as exc:
        return False, None, "payout unavailable: %r" % exc
    if resp.status_code >= 300:
        return False, None, "payout returned HTTP %d" % resp.status_code
    try:
        data = resp.json()
    except ValueError:
        data = {}
    status = str(data.get("status") or "completed").lower()
    payout_id = data.get("payoutId") or data.get("id")
    if status in ("failed", "declined", "error"):
        return False, payout_id, "payout status %s" % status
    return True, payout_id, status


def _decide(policy_ok: Optional[bool], fraud: Optional[Dict[str, Any]], amount: float) -> Tuple[str, str, Optional[str]]:
    """Automatic decision: (status, reason, review kind). Status "review" refers the claim to an adjuster."""
    if policy_ok is None:
        return "pending", "policy verification unavailable", None
    if fraud is None:
        return "pending", "fraud scoring unavailable", None
    score = fraud["score"]
    if score > config.FRAUD_REJECT_THRESHOLD:
        return "rejected", "fraud score %.2f above %.2f" % (score, config.FRAUD_REJECT_THRESHOLD), None
    if score >= config.FRAUD_APPROVAL_THRESHOLD:
        return "review", "fraud score %.2f requires manual review" % score, "fraud"
    if amount > config.ADJUSTER_REVIEW_AMOUNT:
        return (
            "review",
            "amount %.2f %s above the %.0f %s adjuster review limit"
            % (amount, config.CLAIMS_CURRENCY, config.ADJUSTER_REVIEW_AMOUNT, config.CLAIMS_CURRENCY),
            "amount",
        )
    return "approved", "fraud score %.2f below %.2f" % (score, config.FRAUD_APPROVAL_THRESHOLD), None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _next_payment_run(now: datetime) -> datetime:
    """Payment runs happen on the clock, every PAYMENT_RUN_INTERVAL_SECONDS (for 900: :00, :15, :30, :45)."""
    interval = max(config.PAYMENT_RUN_INTERVAL_SECONDS, 1.0)
    return datetime.fromtimestamp((math.floor(now.timestamp() / interval) + 1) * interval, tz=timezone.utc)


def _claim_attrs(claim: "db.Claim") -> Dict[str, Any]:
    return {
        "claim.id": claim.id,
        "claim.type": claim.claim_type,
        "claim.amount": claim.amount,
        "policy.id": claim.policy_id,
        "customer.id": claim.customer_id,
    }


def _log_decision(claim: "db.Claim", **extra: Any) -> None:
    """The business step line for a decision: "decided" (approved or rejected) or "referred" (to an adjuster)."""
    fields = {
        **_claim_attrs(claim),
        "claim.currency": claim.currency or config.CLAIMS_CURRENCY,
        "claim.status": claim.status,
        "claim.reason": claim.status_reason,
        "claim.fraud_score": claim.fraud_score,
        "claim.fraud_decision": claim.fraud_decision,
        "claim.decided_by": claim.decided_by,
        "claim.review_kind": claim.review_kind,
        "claim.review_due_at": db._iso(claim.review_due_at),
        "claim.payout_due_at": db._iso(claim.payout_due_at),
        **extra,
    }
    fields = {k: v for k, v in fields.items() if v is not None}
    if claim.status == "review":
        log.info("claim %s referred to an adjuster: %s", claim.id, claim.status_reason, extra=fields)
    else:
        log.info("claim %s decided: %s (%s)", claim.id, claim.status, claim.status_reason, extra=fields)


def _record_metrics(claim_type: str, decision: str, amount: float, started: float) -> None:
    claims_submitted.add(1, {"claim_type": claim_type, "decision": decision})
    claims_amount.record(amount, {"claim_type": claim_type, "currency": config.CLAIMS_CURRENCY})
    claims_duration.record((time.perf_counter() - started) * 1000.0, {"claim_type": claim_type, "decision": decision})


# -- claim lifecycle ------------------------------------------------------------------------------
# Runs in the background of every replica. A claim is taken with a conditional update (db.take), so two replicas never
# review or pay the same claim. Every step is logged with its business fields; Dynatrace captures the business events.
ADJUSTER_APPROVED = {
    "amount": "adjuster approved: damage assessment supports the claimed amount",
    "fraud": "adjuster approved: fraud indicators cleared",
}
ADJUSTER_REJECTED = {
    "amount": (
        "adjuster rejected: damage not covered by the policy terms",
        "adjuster rejected: claimed amount not supported by the damage assessment",
    ),
    "fraud": ("adjuster rejected: fraud indicators confirmed",),
}
_BATCH = 500


async def _review_claim(claim: "db.Claim") -> None:
    if not await asyncio.to_thread(db.take, claim.id, "review", None, "reviewing", claim.payout_status):
        return
    kind = claim.review_kind or "amount"
    with tracer.start_as_current_span("claims.adjuster_review", attributes=_claim_attrs(claim)) as span:
        rate = config.ADJUSTER_FRAUD_APPROVAL_RATE if kind == "fraud" else config.ADJUSTER_APPROVAL_RATE
        now = _utcnow()
        claim.decided_by, claim.decided_at = "adjuster", now
        if random.random() < rate:
            claim.status, claim.status_reason = "approved", ADJUSTER_APPROVED.get(kind, ADJUSTER_APPROVED["amount"])
            claim.payout_status, claim.payout_due_at = "scheduled", _next_payment_run(now)
        else:
            claim.status = "rejected"
            claim.status_reason = random.choice(ADJUSTER_REJECTED.get(kind, ADJUSTER_REJECTED["amount"]))
        span.set_attribute("claim.status", claim.status)
        claim = await asyncio.to_thread(db.save_claim, claim)
        _log_decision(claim)


async def _pay_claim(http: httpx.AsyncClient, claim: "db.Claim") -> None:
    if not await asyncio.to_thread(db.take, claim.id, "approved", "scheduled", "approved", "processing"):
        return
    attrs = _claim_attrs(claim)
    with tracer.start_as_current_span("claims.payout", attributes=attrs) as span:
        ok, payout_id, detail = await _request_payout(http, claim)
        claim.payout_attempts = (claim.payout_attempts or 0) + 1
        claim.payout_id = str(payout_id) if payout_id else claim.payout_id
        now = _utcnow()
        if ok:
            claim.status, claim.payout_status, claim.paid_at = "paid", detail, now
        elif claim.payout_attempts < config.PAYOUT_MAX_ATTEMPTS:
            claim.payout_status, claim.payout_due_at = "scheduled", _next_payment_run(now)
            span.set_status(Status(StatusCode.ERROR, detail))
        else:
            claim.status, claim.payout_status, claim.status_reason = "pending", "failed", detail
            span.set_status(Status(StatusCode.ERROR, detail))
        span.set_attribute("claim.status", claim.status)
        try:
            claim = await asyncio.to_thread(db.save_claim, claim)
        except Exception as exc:  # noqa: BLE001
            log.error("claim %s payout state not stored: %r", claim.id, exc, extra=attrs)
            return
    fields = {
        **attrs,
        "claim.currency": claim.currency or config.CLAIMS_CURRENCY,
        "claim.payout_id": claim.payout_id,
        "claim.payout_attempts": claim.payout_attempts,
    }
    if not ok:
        fields["claim.payout_error"] = detail
    if ok:
        log.info("claim %s paid: payout %s", claim.id, claim.payout_id, extra=fields)
    elif claim.status == "approved":
        log.warning(
            "claim %s payout failed (attempt %d of %d), retrying in the payment run at %s: %s",
            claim.id,
            claim.payout_attempts,
            config.PAYOUT_MAX_ATTEMPTS,
            db._iso(claim.payout_due_at),
            detail,
            extra=fields,
        )
    else:
        log.warning("claim %s payout failed %d times, left pending: %s", claim.id, claim.payout_attempts, detail, extra=fields)


async def _lifecycle_tick(http: httpx.AsyncClient) -> None:
    now = _utcnow()
    for claim in await asyncio.to_thread(db.due_reviews, now, _BATCH):
        await _review_claim(claim)
    due = await asyncio.to_thread(db.due_payouts, _utcnow(), _BATCH)
    if not due:
        return
    with tracer.start_as_current_span("claims.payment_run") as span:
        span.set_attribute("claims.payment_run.size", len(due))
        log.info("payment run: paying %d approved claims", len(due), extra={"claims.payment_run.size": len(due)})
        limit = asyncio.Semaphore(config.PAYOUT_CONCURRENCY)

        async def pay(claim: "db.Claim") -> None:
            async with limit:
                await _pay_claim(http, claim)

        await asyncio.gather(*(pay(c) for c in due))


async def _lifecycle_loop(http: httpx.AsyncClient) -> None:
    while not db.is_ready():
        await asyncio.sleep(1.0)
    try:
        released = await asyncio.to_thread(db.release_stale, _utcnow() - timedelta(minutes=5))
        if released:
            log.info("claim lifecycle: released %d claims left in progress", released)
    except Exception as exc:  # noqa: BLE001
        log.warning("claim lifecycle: could not release stale claims: %r", exc)
    log.info(
        "claim lifecycle started: adjuster review above %.0f %s in %.0f-%.0f s, payment run every %.0f s",
        config.ADJUSTER_REVIEW_AMOUNT,
        config.CLAIMS_CURRENCY,
        config.ADJUSTER_REVIEW_MIN_SECONDS,
        config.ADJUSTER_REVIEW_MAX_SECONDS,
        config.PAYMENT_RUN_INTERVAL_SECONDS,
    )
    released_at = time.monotonic()
    while True:
        try:
            if time.monotonic() - released_at > 600:
                released_at = time.monotonic()
                await asyncio.to_thread(db.release_stale, _utcnow() - timedelta(minutes=5))
            await _lifecycle_tick(http)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("claim lifecycle tick failed: %r", exc)
        await asyncio.sleep(max(config.LIFECYCLE_INTERVAL_SECONDS, 1.0))


# -- routes --------------------------------------------------------------------------------------
@app.get("/health")
async def health() -> Dict[str, str]:
    return {"status": "ok"}


@app.post("/api/claims", status_code=201)
async def submit_claim(req: ClaimRequest):
    started = time.perf_counter()
    http: httpx.AsyncClient = app.state.http
    server_span = trace.get_current_span()
    claim_id = _new_claim_id()
    attrs = {
        "claim.id": claim_id,
        "claim.type": req.claimType,
        "claim.amount": req.amount,
        "policy.id": req.policyId,
        "customer.id": req.customerId,
    }
    server_span.set_attributes(attrs)
    # Business steps are logged (and on the spans) with their business fields. The service sends no business events
    # itself: Dynatrace captures them from these logs and spans (docs/ARCHITECTURE.md §6.5).
    log.info("claim %s received", claim_id, extra={**attrs, "claim.currency": config.CLAIMS_CURRENCY})

    with tracer.start_as_current_span("claims.process", attributes=attrs) as process_span:
        # 1. Verify the policy with policy-management-backend.
        policy_ok, _policy = await _verify_policy(http, req.policyId, req.customerId)
        process_span.set_attribute("policy.verified", str(policy_ok).lower())
        if policy_ok is False:
            _record_metrics(req.claimType, "invalid_policy", req.amount, started)
            log.info(
                "claim %s decided: rejected (policy %s not found)",
                claim_id,
                req.policyId,
                extra={
                    **attrs,
                    "claim.currency": config.CLAIMS_CURRENCY,
                    "claim.status": "rejected",
                    "claim.reason": "policy %s not found" % req.policyId,
                    "claim.decided_by": "auto",
                    "claim.processing_ms": round((time.perf_counter() - started) * 1000.0, 1),
                },
            )
            return JSONResponse(
                status_code=422, content={"error": "policy_not_found", "detail": "Policy %s not found" % req.policyId}
            )

        # 2. Coverage validation (claims.errorRate problem pattern lives here).
        try:
            with tracer.start_as_current_span("claims.validate_coverage") as validate_span:
                if flags.get(FLAG_ERROR_RATE):
                    percent = flags.param(FLAG_ERROR_RATE, "percent", 30)
                    if random.random() * 100.0 < percent:
                        _mark_flag(FLAG_ERROR_RATE, validate_span, process_span, server_span)
                        log.warning(
                            "problem pattern %s active: failing claim %s",
                            FLAG_ERROR_RATE,
                            claim_id,
                            extra={"feature_flag.key": FLAG_ERROR_RATE, **attrs},
                        )
                        raise ClaimProcessingError(
                            "Coverage validation failed for claim %s: policy rules engine returned no result" % claim_id
                        )
        except ClaimProcessingError as exc:
            for span in (process_span, server_span):
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
            _record_metrics(req.claimType, "error", req.amount, started)
            log.error("claim %s failed: %s", claim_id, exc, exc_info=True, extra=attrs)
            return JSONResponse(status_code=500, content={"error": "claim_processing_failed", "claimId": claim_id})

        # 3. Document / OCR processing.
        await _process_documents(claim_id, process_span, server_span)

        # 4. Fraud scoring.
        fraud = await _score_fraud(http, claim_id, req) if policy_ok else None
        if fraud is not None:
            process_span.set_attribute("fraud.score", fraud["score"])

        # 5. Decide and persist. Referred claims get an adjuster review date, approved claims a payment run.
        status, reason, review_kind = _decide(policy_ok, fraud, req.amount)
        now = _utcnow()
        claim = db.Claim(
            id=claim_id,
            customer_id=req.customerId,
            policy_id=req.policyId,
            claim_type=req.claimType,
            amount=req.amount,
            currency=config.CLAIMS_CURRENCY,
            description=req.description,
            incident_date=req.incidentDate or date.today().isoformat(),
            status=status,
            status_reason=reason,
            policy_verified=None if policy_ok is None else str(policy_ok).lower(),
            fraud_score=fraud["score"] if fraud else None,
            fraud_decision=(fraud or {}).get("decision"),
            fraud_reasons="\n".join(str(r) for r in (fraud or {}).get("reasons") or []),
            payout_attempts=0,
        )
        if status in ("approved", "rejected", "review"):
            claim.decided_by, claim.decided_at = "auto", now
        if status == "review":
            claim.review_kind = review_kind
            claim.review_due_at = now + timedelta(
                seconds=random.uniform(config.ADJUSTER_REVIEW_MIN_SECONDS, config.ADJUSTER_REVIEW_MAX_SECONDS)
            )
        elif status == "approved":
            claim.payout_status, claim.payout_due_at = "scheduled", _next_payment_run(now)
        try:
            claim = await asyncio.to_thread(db.save_claim, claim)
        except Exception as exc:  # noqa: BLE001
            for span in (process_span, server_span):
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, "database unavailable"))
            _record_metrics(req.claimType, "error", req.amount, started)
            log.error("claim %s could not be stored: %r", claim_id, exc, extra=attrs)
            return JSONResponse(status_code=503, content={"error": "database_unavailable", "claimId": claim_id})

        process_span.set_attribute("claim.status", claim.status)
        server_span.set_attribute("claim.status", claim.status)

    _record_metrics(req.claimType, claim.status, req.amount, started)
    processing_ms = round((time.perf_counter() - started) * 1000.0, 1)
    if claim.status in ("approved", "rejected", "review"):
        _log_decision(claim, **{"claim.processing_ms": processing_ms})
    else:
        log.info(
            "claim %s left pending: %s",
            claim_id,
            claim.status_reason,
            extra={**attrs, "claim.status": claim.status, "claim.reason": claim.status_reason},
        )
    return claim.to_dict()


@app.get("/api/claims/{claim_id}")
async def get_claim(claim_id: str):
    trace.get_current_span().set_attribute("claim.id", claim_id)
    try:
        claim = await asyncio.to_thread(db.get_claim, claim_id)
    except Exception as exc:  # noqa: BLE001
        log.error("claim lookup failed: %r", exc)
        return JSONResponse(status_code=503, content={"error": "database_unavailable"})
    if claim is None:
        return JSONResponse(status_code=404, content={"error": "not_found", "detail": "Claim %s not found" % claim_id})
    return claim.to_dict()


@app.get("/api/claims")
async def list_claims(customerId: Optional[str] = Query(default=None), limit: int = Query(default=100, ge=1, le=500)):
    if customerId:
        trace.get_current_span().set_attribute("customer.id", customerId)
    try:
        claims: List[db.Claim] = await asyncio.to_thread(db.list_claims, customerId, limit)
    except Exception as exc:  # noqa: BLE001
        log.error("claim listing failed: %r", exc)
        return JSONResponse(status_code=503, content={"error": "database_unavailable"})
    return [c.to_dict() for c in claims]
