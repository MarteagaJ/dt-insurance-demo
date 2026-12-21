"""Environment-driven configuration (see docs/ARCHITECTURE.md §3 and §6)."""
from __future__ import annotations

import os

SERVICE_NAME = "claims-service"
SERVICE_NAMESPACE = "lakeside-mutual"


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


PORT = int(_env("PORT", "8220"))
APP_VERSION = _env("APP_VERSION", "1.0.0")
DEPLOYMENT_ENV = _env("DEPLOYMENT_ENV", "demo")
LOG_FORMAT = _env("LOG_FORMAT", "json").lower()
LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()

POLICYMANAGEMENT_BASEURL = _env("POLICYMANAGEMENT_BASEURL", "http://policy-management-backend:8090").rstrip("/")
FRAUD_SERVICE_URL = _env("FRAUD_SERVICE_URL", "http://fraud-detection-service:8230").rstrip("/")
BILLING_SERVICE_URL = _env("BILLING_SERVICE_URL", "http://billing-service:8240").rstrip("/")
FLAG_SERVICE_URL = _env("FLAG_SERVICE_URL", "http://feature-flag-service:8200").rstrip("/")
FLAG_POLL_INTERVAL_SECONDS = _float("FLAG_POLL_INTERVAL_SECONDS", 5.0)
DOWNSTREAM_TIMEOUT_SECONDS = _float("DOWNSTREAM_TIMEOUT_SECONDS", 10.0)

FRAUD_APPROVAL_THRESHOLD = _float("FRAUD_APPROVAL_THRESHOLD", 0.7)
FRAUD_REJECT_THRESHOLD = _float("FRAUD_REJECT_THRESHOLD", 0.9)
CLAIMS_CURRENCY = _env("CLAIMS_CURRENCY", "CHF")

# Persistence: Postgres when DB_HOST is set, otherwise SQLite.
DATABASE_URL = _env("DATABASE_URL")
DB_HOST = _env("DB_HOST")
DB_PORT = int(_env("DB_PORT", "5432"))
DB_USER = _env("DB_USER", "lakeside")
DB_PASSWORD = _env("DB_PASSWORD", "lakeside")
DB_NAME = _env("DB_NAME", "claims")
SQLITE_PATH = _env("SQLITE_PATH", "/tmp/claims.db")

# Dynatrace (§6.1)
DT_ENV_URL = _env("DT_ENV_URL").rstrip("/")
DT_API_TOKEN = _env("DT_API_TOKEN")
DT_API_TOKEN_TYPE = _env("DT_API_TOKEN_TYPE", "auto").lower()


def dt_auth_header(token: str) -> str:
    """Authorization value for a Dynatrace token.

    Classic access tokens (dt0c01...) use the "Api-Token" scheme, platform tokens (dt0s16...) use
    "Bearer". DT_API_TOKEN_TYPE=platform|classic overrides the prefix detection.
    """
    t = (token or "").strip()
    if DT_API_TOKEN_TYPE == "platform":
        return "Bearer " + t
    if DT_API_TOKEN_TYPE == "classic":
        return "Api-Token " + t
    if t.lower().startswith(("bearer ", "api-token ")):
        return t
    return ("Bearer " if t.startswith("dt0s") else "Api-Token ") + t
BIZEVENTS_ENABLED = _env("BIZEVENTS_ENABLED", "true").lower() == "true"
