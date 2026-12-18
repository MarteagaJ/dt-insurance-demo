"""claims-service: first notice of loss -> fraud scoring -> decision -> payout (ARCHITECTURE.md §4.3)."""
from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date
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
from .bizevents import CLAIM_DECIDED, CLAIM_SUBMITTED, bizevents  # noqa: E402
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
    log.info(
        "claims-service %s starting on port %d (db=%s, bizevents=%s, flags=%s)",
        config.APP_VERSION,
        config.PORT,
        db.describe_engine(),
        bizevents.describe(),
        config.FLAG_SERVICE_URL,
    )
    try:
        yield
    finally:
        await flags.stop()
        await bizevents.close()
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


def _decide(policy_ok: Optional[bool], fraud: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if policy_ok is None:
        return "pending", "policy verification unavailable"
    if fraud is None:
        return "pending", "fraud scoring unavailable"
    score = fraud["score"]
    if score < config.FRAUD_APPROVAL_THRESHOLD:
        return "approved", "fraud score %.2f below %.2f" % (score, config.FRAUD_APPROVAL_THRESHOLD)
    if score <= config.FRAUD_REJECT_THRESHOLD:
        return "review", "fraud score %.2f requires manual review" % score
    return "rejected", "fraud score %.2f above %.2f" % (score, config.FRAUD_REJECT_THRESHOLD)


def _record_metrics(claim_type: str, decision: str, amount: float, started: float) -> None:
    claims_submitted.add(1, {"claim_type": claim_type, "decision": decision})
    claims_amount.record(amount, {"claim_type": claim_type, "currency": config.CLAIMS_CURRENCY})
    claims_duration.record((time.perf_counter() - started) * 1000.0, {"claim_type": claim_type, "decision": decision})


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
    log.info("claim %s received", claim_id, extra=attrs)
    bizevents.send(
        CLAIM_SUBMITTED,
        {
            "claimId": claim_id,
            "customerId": req.customerId,
            "policyId": req.policyId,
            "claimType": req.claimType,
            "amount": req.amount,
            "currency": config.CLAIMS_CURRENCY,
        },
    )

    with tracer.start_as_current_span("claims.process", attributes=attrs) as process_span:
        # 1. Verify the policy with policy-management-backend.
        policy_ok, _policy = await _verify_policy(http, req.policyId, req.customerId)
        process_span.set_attribute("policy.verified", str(policy_ok).lower())
        if policy_ok is False:
            _record_metrics(req.claimType, "invalid_policy", req.amount, started)
            log.info("claim %s rejected: policy %s not found", claim_id, req.policyId, extra=attrs)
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

        # 5. Decide and persist.
        status, reason = _decide(policy_ok, fraud)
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
        )
        try:
            claim = await asyncio.to_thread(db.save_claim, claim)
        except Exception as exc:  # noqa: BLE001
            for span in (process_span, server_span):
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, "database unavailable"))
            _record_metrics(req.claimType, "error", req.amount, started)
            log.error("claim %s could not be stored: %r", claim_id, exc, extra=attrs)
            return JSONResponse(status_code=503, content={"error": "database_unavailable", "claimId": claim_id})

        # 6. Auto-approved claims are paid out through billing-service.
        if status == "approved":
            ok, payout_id, detail = await _request_payout(http, claim)
            claim.payout_id = str(payout_id) if payout_id else None
            if ok:
                claim.payout_status = detail
            else:
                claim.status, claim.payout_status = "pending", "failed"
                claim.status_reason = detail
                log.warning("claim %s payout failed, left pending: %s", claim_id, detail, extra=attrs)
            try:
                claim = await asyncio.to_thread(db.save_claim, claim)
            except Exception as exc:  # noqa: BLE001
                log.error("claim %s payout state not stored: %r", claim_id, exc, extra=attrs)

        process_span.set_attribute("claim.status", claim.status)
        server_span.set_attribute("claim.status", claim.status)

    _record_metrics(req.claimType, claim.status, req.amount, started)
    log.info("claim %s decided: %s (%s)", claim_id, claim.status, claim.status_reason, extra={**attrs, "claim.status": claim.status})
    bizevents.send(
        CLAIM_DECIDED,
        {
            "claimId": claim_id,
            "customerId": req.customerId,
            "policyId": req.policyId,
            "claimType": req.claimType,
            "amount": req.amount,
            "currency": config.CLAIMS_CURRENCY,
            "status": claim.status,
            "reason": claim.status_reason,
            "fraudScore": claim.fraud_score,
            "fraudDecision": claim.fraud_decision,
            "payoutId": claim.payout_id,
            "payoutStatus": claim.payout_status,
            "processingMs": round((time.perf_counter() - started) * 1000.0, 1),
        },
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
