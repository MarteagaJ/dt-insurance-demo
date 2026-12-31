"""Persistence: SQLAlchemy 2.x on Postgres (DB_HOST set) or SQLite (fallback)."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import DateTime, Float, Integer, String, Text, create_engine, inspect, select, text, update
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from . import config

log = logging.getLogger("claims.db")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    policy_id: Mapped[str] = mapped_column(String(64), index=True)
    claim_type: Mapped[str] = mapped_column(String(16))
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="CHF")
    description: Mapped[str] = mapped_column(Text, default="")
    incident_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    policy_verified: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    fraud_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fraud_decision: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    fraud_reasons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payout_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payout_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    status_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Lifecycle (asynchronous decision and payout, see main.py "claim lifecycle"). Added 2026-12-31; init_db adds the
    # columns to an existing table.
    decided_by: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    review_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    payout_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    payout_attempts: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "customerId": self.customer_id,
            "policyId": self.policy_id,
            "claimType": self.claim_type,
            "amount": self.amount,
            "currency": self.currency,
            "description": self.description,
            "incidentDate": self.incident_date,
            "status": self.status,
            "statusReason": self.status_reason,
            "policyVerified": {"true": True, "false": False}.get(self.policy_verified or ""),
            "fraudScore": self.fraud_score,
            "fraudDecision": self.fraud_decision,
            "fraudReasons": [r for r in (self.fraud_reasons or "").split("\n") if r],
            "payoutId": self.payout_id,
            "payoutStatus": self.payout_status,
            "decidedBy": self.decided_by,
            "decidedAt": _iso(self.decided_at),
            "reviewDueAt": _iso(self.review_due_at),
            "payoutScheduledAt": _iso(self.payout_due_at),
            "paidAt": _iso(self.paid_at),
            "createdAt": _iso(self.created_at),
            "updatedAt": _iso(self.updated_at),
        }


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _postgres_url(database: str) -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=config.DB_USER,
        password=config.DB_PASSWORD,
        host=config.DB_HOST,
        port=config.DB_PORT,
        database=database,
    )


def build_engine() -> Engine:
    if config.DATABASE_URL:
        return create_engine(config.DATABASE_URL, pool_pre_ping=True)
    if config.DB_HOST:
        return create_engine(
            _postgres_url(config.DB_NAME), pool_pre_ping=True, pool_size=10, max_overflow=10, pool_timeout=10
        )
    if config.SQLITE_PATH == ":memory:":
        return create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
    return create_engine("sqlite:///" + config.SQLITE_PATH, connect_args={"check_same_thread": False})


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
_ready = threading.Event()


def describe_engine() -> str:
    return engine.url.render_as_string(hide_password=True)


def _create_database_if_missing() -> None:
    """Postgres only: create DB_NAME if it does not exist yet (idempotent)."""
    admin = create_engine(_postgres_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": config.DB_NAME}).first()
            if not exists:
                conn.execute(text('CREATE DATABASE "%s"' % config.DB_NAME.replace('"', "")))
                log.info("created database %s", config.DB_NAME)
    finally:
        admin.dispose()


def init_db(max_wait_seconds: float = 300.0) -> None:
    """Create tables, retrying while the database comes up. Runs in a background thread."""
    deadline = time.monotonic() + max_wait_seconds
    delay = 1.0
    while True:
        try:
            Base.metadata.create_all(engine)
            _add_missing_columns()
            _ready.set()
            log.info("database ready (%s)", describe_engine())
            return
        except OperationalError as exc:
            if config.DB_HOST and "does not exist" in str(exc):
                try:
                    _create_database_if_missing()
                    continue
                except Exception as create_exc:  # noqa: BLE001
                    log.warning("could not create database %s: %s", config.DB_NAME, create_exc)
            if time.monotonic() > deadline:
                log.error("database not reachable after %.0fs: %s", max_wait_seconds, exc)
                return
            log.warning("database not ready (%s), retrying in %.0fs", exc.__class__.__name__, delay)
            time.sleep(delay)
            delay = min(delay * 2, 15.0)


def _add_missing_columns() -> None:
    """create_all does not alter an existing table: add columns (and their indexes) that a newer version declares."""
    table = Claim.__table__
    existing = {c["name"] for c in inspect(engine).get_columns(table.name)}
    missing = [c for c in table.columns if c.name not in existing]
    if not missing:
        return
    with engine.begin() as conn:
        for column in missing:
            ddl = "ALTER TABLE %s ADD COLUMN %s %s" % (table.name, column.name, column.type.compile(dialect=engine.dialect))
            conn.execute(text(ddl))
            log.info("added column %s.%s", table.name, column.name)
    for index in table.indexes:
        index.create(engine, checkfirst=True)


def is_ready() -> bool:
    return _ready.is_set()


# -- repository functions (sync; call through asyncio.to_thread) --------------------------------
def save_claim(claim: Claim) -> Claim:
    with SessionLocal() as session:
        merged = session.merge(claim)
        session.commit()
        return merged


def get_claim(claim_id: str) -> Optional[Claim]:
    with SessionLocal() as session:
        return session.get(Claim, claim_id)


def list_claims(customer_id: Optional[str], limit: int = 100) -> List[Claim]:
    with SessionLocal() as session:
        stmt = select(Claim).order_by(Claim.created_at.desc()).limit(limit)
        if customer_id:
            stmt = stmt.where(Claim.customer_id == customer_id)
        return list(session.scalars(stmt))


def due_reviews(now: datetime, limit: int) -> List[Claim]:
    """Claims referred to an adjuster whose review is due."""
    with SessionLocal() as session:
        stmt = (
            select(Claim)
            .where(Claim.status == "review", Claim.review_due_at.is_not(None), Claim.review_due_at <= now)
            .order_by(Claim.review_due_at)
            .limit(limit)
        )
        return list(session.scalars(stmt))


def due_payouts(now: datetime, limit: int) -> List[Claim]:
    """Approved claims whose payout is scheduled in a payment run that is due."""
    with SessionLocal() as session:
        stmt = (
            select(Claim)
            .where(
                Claim.status == "approved",
                Claim.payout_status == "scheduled",
                Claim.payout_due_at.is_not(None),
                Claim.payout_due_at <= now,
            )
            .order_by(Claim.payout_due_at)
            .limit(limit)
        )
        return list(session.scalars(stmt))


def take(claim_id: str, status: str, payout_status: Optional[str], new_status: str, new_payout_status: Optional[str]) -> bool:
    """Move a claim to an in-progress state only if it is still in the expected state (a lock between workers)."""
    with SessionLocal() as session:
        stmt = update(Claim).where(Claim.id == claim_id, Claim.status == status)
        if payout_status is not None:
            stmt = stmt.where(Claim.payout_status == payout_status)
        result = session.execute(stmt.values(status=new_status, payout_status=new_payout_status, updated_at=utcnow()))
        session.commit()
        return result.rowcount == 1


def release_stale(older_than: datetime) -> int:
    """Return claims left in progress by a stopped worker to their due state."""
    with SessionLocal() as session:
        n = session.execute(
            update(Claim)
            .where(Claim.status == "reviewing", Claim.updated_at < older_than)
            .values(status="review", updated_at=utcnow())
        ).rowcount
        n += session.execute(
            update(Claim)
            .where(Claim.status == "approved", Claim.payout_status == "processing", Claim.updated_at < older_than)
            .values(payout_status="scheduled", updated_at=utcnow())
        ).rowcount
        session.commit()
        return n
