"""OpenTelemetry setup for claims-service.

Implements docs/ARCHITECTURE.md §6.2 (export target resolution) and §6.3 (resource attributes)
for traces, metrics and logs, plus JSON stdout logging with trace_id/span_id.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional
from urllib.parse import unquote

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import (
    Counter,
    Histogram,
    MeterProvider,
    ObservableCounter,
    ObservableGauge,
    ObservableUpDownCounter,
    UpDownCounter,
)
from opentelemetry.sdk.metrics.export import AggregationTemporality, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config

log = logging.getLogger("claims.telemetry")

ENRICHMENT_DIR = "/var/lib/dynatrace/enrichment"
# Loggers whose records must never be bridged to OTLP (avoids export-failure feedback loops).
_NO_BRIDGE_PREFIXES = ("opentelemetry", "urllib3", "grpc", "httpx", "httpcore")

DELTA = {
    Counter: AggregationTemporality.DELTA,
    UpDownCounter: AggregationTemporality.CUMULATIVE,
    Histogram: AggregationTemporality.DELTA,
    ObservableCounter: AggregationTemporality.DELTA,
    ObservableUpDownCounter: AggregationTemporality.CUMULATIVE,
    ObservableGauge: AggregationTemporality.CUMULATIVE,
}


# --------------------------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------------------------
class JsonFormatter(logging.Formatter):
    _std = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime", "taskName", "color_message"}

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service.name": config.SERVICE_NAME,
        }
        span_ctx = trace.get_current_span().get_span_context()
        if span_ctx.is_valid:
            payload["trace_id"] = format(span_ctx.trace_id, "032x")
            payload["span_id"] = format(span_ctx.span_id, "016x")
        for key, value in record.__dict__.items():
            if key not in self._std and not key.startswith(("otelSpan", "otelTrace", "otelService")):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        span_ctx = trace.get_current_span().get_span_context()
        if span_ctx.is_valid:
            base += " trace_id=%032x span_id=%016x" % (span_ctx.trace_id, span_ctx.span_id)
        return base


class _HealthAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "/health" not in record.getMessage()


class _NoBridgeFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(_NO_BRIDGE_PREFIXES)


def setup_logging() -> None:
    root = logging.getLogger()
    root.setLevel(config.LOG_LEVEL)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    if config.LOG_FORMAT == "text":
        handler.setFormatter(TextFormatter("%(asctime)s %(levelname)s %(name)s - %(message)s"))
    else:
        handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    logging.getLogger("uvicorn.access").addFilter(_HealthAccessFilter())
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# --------------------------------------------------------------------------------------------
# Export target resolution (§6.2)
# --------------------------------------------------------------------------------------------
@dataclass
class ExportConfig:
    target: str  # env | dynatrace | collector | none
    endpoint: str = ""
    protocol: str = "http/protobuf"
    headers: Dict[str, str] = field(default_factory=dict)
    delta: bool = True


def parse_headers(raw: str) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    for part in (raw or "").split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.strip():
            headers[unquote(key.strip())] = unquote(value.strip())
    return headers


def resolve_export_config(env: Optional[Dict[str, str]] = None) -> ExportConfig:
    env = dict(os.environ) if env is None else env

    def get(name: str) -> str:
        return (env.get(name) or "").strip()

    if get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return ExportConfig(
            target="env",
            endpoint=get("OTEL_EXPORTER_OTLP_ENDPOINT"),
            protocol=get("OTEL_EXPORTER_OTLP_PROTOCOL") or "http/protobuf",
        )

    target = (get("OTEL_EXPORT_TARGET") or "auto").lower()
    dt_url = get("DT_ENV_URL").rstrip("/")
    dt_token = get("DT_API_TOKEN")
    if target == "auto":
        if get("OTEL_COLLECTOR_ENDPOINT"):
            target = "collector"
        elif dt_url and dt_token:
            target = "dynatrace"
        else:
            target = "none"

    if target == "dynatrace":
        if not (dt_url and dt_token):
            log.warning("OTEL_EXPORT_TARGET=dynatrace but DT_ENV_URL/DT_API_TOKEN missing; OTel export disabled")
            return ExportConfig(target="none")
        return ExportConfig(
            target="dynatrace",
            endpoint=dt_url + "/api/v2/otlp",
            protocol="http/protobuf",
            headers={"Authorization": config.dt_auth_header(dt_token)},
            delta=True,
        )
    if target == "collector":
        endpoint = get("OTEL_COLLECTOR_ENDPOINT").rstrip("/")
        if not endpoint:
            log.warning("OTEL_EXPORT_TARGET=collector but OTEL_COLLECTOR_ENDPOINT missing; OTel export disabled")
            return ExportConfig(target="none")
        protocol = (get("OTEL_COLLECTOR_PROTOCOL") or "http/protobuf").lower()
        return ExportConfig(
            target="collector",
            endpoint=endpoint,
            protocol="grpc" if protocol == "grpc" else "http/protobuf",
            headers=parse_headers(get("OTEL_COLLECTOR_HEADERS")),
            delta=get("OTEL_COLLECTOR_METRICS_TEMPORALITY").lower() != "cumulative",
        )
    return ExportConfig(target="none")


def _build_exporters(cfg: ExportConfig):
    """Return (span_exporter, metric_exporter, log_exporter) for the resolved config."""
    temporality = DELTA if cfg.delta else None
    if cfg.target == "env":
        # Escape hatch: the exporters read the standard OTEL_EXPORTER_OTLP_* variables themselves.
        if cfg.protocol == "grpc":
            from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        else:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        return OTLPSpanExporter(), OTLPMetricExporter(), OTLPLogExporter()

    if cfg.protocol == "grpc":
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        insecure = not cfg.endpoint.startswith("https://")
        headers = {k.lower(): v for k, v in cfg.headers.items()}
        return (
            OTLPSpanExporter(endpoint=cfg.endpoint, headers=headers, insecure=insecure),
            OTLPMetricExporter(
                endpoint=cfg.endpoint, headers=headers, insecure=insecure, preferred_temporality=temporality
            ),
            OTLPLogExporter(endpoint=cfg.endpoint, headers=headers, insecure=insecure),
        )

    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return (
        OTLPSpanExporter(endpoint=cfg.endpoint + "/v1/traces", headers=dict(cfg.headers)),
        OTLPMetricExporter(
            endpoint=cfg.endpoint + "/v1/metrics", headers=dict(cfg.headers), preferred_temporality=temporality
        ),
        OTLPLogExporter(endpoint=cfg.endpoint + "/v1/logs", headers=dict(cfg.headers)),
    )


# --------------------------------------------------------------------------------------------
# Resource (§6.3)
# --------------------------------------------------------------------------------------------
def _read_properties(path: str) -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    attrs[key.strip()] = value.strip()
    except OSError:
        pass
    return attrs


def _read_json(path: str) -> Dict[str, str]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def dynatrace_enrichment() -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    attrs.update(_read_properties(os.path.join(ENRICHMENT_DIR, "dt_metadata.properties")))
    attrs.update(_read_properties(os.path.join(ENRICHMENT_DIR, "dt_host_metadata.properties")))
    attrs.update(_read_json(os.path.join(ENRICHMENT_DIR, "dt_metadata.json")))
    return attrs


def build_resource() -> Resource:
    attrs: Dict[str, str] = {
        "service.name": config.SERVICE_NAME,
        "service.version": config.APP_VERSION,
        "service.namespace": config.SERVICE_NAMESPACE,
        "deployment.environment": config.DEPLOYMENT_ENV,
    }
    attrs.update(dynatrace_enrichment())
    attrs.update(parse_headers(os.getenv("OTEL_RESOURCE_ATTRIBUTES", "")))
    if os.getenv("OTEL_SERVICE_NAME"):
        attrs["service.name"] = os.environ["OTEL_SERVICE_NAME"]
    return Resource.create(attrs)


# --------------------------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------------------------
_state = {"configured": False, "tracer_provider": None, "meter_provider": None, "logger_provider": None}


def setup_telemetry() -> ExportConfig:
    """Configure global tracer, meter and logger providers once. Returns the resolved config."""
    cfg = resolve_export_config()
    if _state["configured"]:
        return cfg
    _state["configured"] = True
    resource = build_resource()

    if cfg.target == "none":
        # SDK providers without exporters: trace ids still flow into logs, nothing leaves the process.
        tracer_provider = TracerProvider(resource=resource)
        meter_provider = MeterProvider(resource=resource)
        trace.set_tracer_provider(tracer_provider)
        metrics.set_meter_provider(meter_provider)
        _state.update(tracer_provider=tracer_provider, meter_provider=meter_provider)
        log.info("OpenTelemetry export disabled (target=none)", extra={"otel.target": "none"})
        return cfg

    span_exporter, metric_exporter, log_exporter = _build_exporters(cfg)

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(tracer_provider)

    reader = PeriodicExportingMetricReader(metric_exporter)
    meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
    metrics.set_meter_provider(meter_provider)

    from opentelemetry._logs import set_logger_provider
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    set_logger_provider(logger_provider)
    bridge = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
    bridge.addFilter(_NoBridgeFilter())
    logging.getLogger().addHandler(bridge)

    _state.update(tracer_provider=tracer_provider, meter_provider=meter_provider, logger_provider=logger_provider)
    # Endpoint only, never headers (they may carry the API token).
    log.info(
        "OpenTelemetry export target=%s endpoint=%s protocol=%s temporality=%s",
        cfg.target,
        cfg.endpoint,
        cfg.protocol,
        "delta" if cfg.delta else "cumulative",
        extra={"otel.target": cfg.target, "otel.endpoint": cfg.endpoint, "otel.protocol": cfg.protocol},
    )
    return cfg


def instrument_app(app, engine) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health", exclude_spans=["receive", "send"])
    HTTPXClientInstrumentor().instrument()
    SQLAlchemyInstrumentor().instrument(engine=engine, enable_commenter=False)


def shutdown_telemetry(timeout_seconds: float = 5.0) -> None:
    """Flush and shut down providers, bounded so an unreachable backend cannot stall exit."""
    import threading

    def _shutdown() -> None:
        for key in ("tracer_provider", "meter_provider", "logger_provider"):
            provider = _state.get(key)
            if provider is not None:
                try:
                    provider.shutdown()
                except Exception:  # noqa: BLE001 - shutdown must never raise
                    pass

    worker = threading.Thread(target=_shutdown, name="otel-shutdown", daemon=True)
    worker.start()
    worker.join(timeout_seconds)


def suppressed():
    """Context manager that suppresses instrumentation (flag polling, bizevent sends)."""
    try:
        from opentelemetry.instrumentation.utils import suppress_instrumentation

        return suppress_instrumentation()
    except ImportError:  # pragma: no cover
        import contextlib

        return contextlib.nullcontext()


tracer = trace.get_tracer("claims-service")
meter = metrics.get_meter("claims-service")
