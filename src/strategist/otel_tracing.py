"""Optional OTLP traces — same env contract as agent-mesh-execution (gRPC to collector)."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

logger = logging.getLogger("strategist.otel")

_initialized = False


def init_otel(default_service_name: str) -> bool:
    """Configure OTLP gRPC exporter when OTEL_EXPORTER_OTLP_* is set. Idempotent."""
    global _initialized
    if _initialized:
        return True
    if os.getenv("OTEL_SDK_DISABLED", "").lower() == "true":
        logger.info("OTel off (OTEL_SDK_DISABLED=true)")
        return False
    raw = (
        os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or ""
    ).strip()
    if not raw:
        return False

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.propagate import set_global_textmap
        from opentelemetry.propagators.composite import CompositePropagator
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    except ImportError:
        logger.warning("OpenTelemetry SDK not installed; skipping traces")
        return False

    propagators = [TraceContextTextMapPropagator()]
    try:
        from opentelemetry.baggage.propagation import W3CBaggagePropagator

        propagators.append(W3CBaggagePropagator())
    except ImportError:
        logger.debug("W3CBaggagePropagator unavailable; trace context only")
    set_global_textmap(CompositePropagator(propagators))

    service = os.getenv("OTEL_SERVICE_NAME", default_service_name)
    endpoint = re.sub(r"^https?://", "", raw).rstrip("/")
    resource = Resource.create({"service.name": service})
    exporter = OTLPSpanExporter(endpoint=endpoint, insecure=True)
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _initialized = True
    logger.info("OTel OTLP gRPC → %s service=%s", endpoint, service)
    return True


def get_tracer(name: str) -> Any:
    from opentelemetry import trace

    return trace.get_tracer(name)
