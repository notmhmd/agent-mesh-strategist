"""Prometheus metrics — opt-in via METRICS_PORT > 0."""

from __future__ import annotations

import logging
import os

from prometheus_client import Counter, Histogram, start_http_server

logger = logging.getLogger("strategist.metrics")

TICKS = Counter(
    "strategist_ticks_total",
    "Strategist loop completions",
    ["result"],
)
MEM0_SEARCH_SECONDS = Histogram(
    "strategist_mem0_search_seconds",
    "Mem0 search HTTP latency (when enabled)",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
)
LLM_SECONDS = Histogram(
    "strategist_llm_seconds",
    "LiteLLM completion latency for regime JSON",
    buckets=(0.25, 0.5, 1.0, 2.0, 5.0, 15.0, 30.0, 60.0, 120.0),
)


def start_metrics_server() -> None:
    port = int(os.getenv("METRICS_PORT", "0"))
    if port <= 0:
        return
    start_http_server(port)
    logger.info("Prometheus metrics on :%s/metrics", port)


def observe_mem0_search(seconds: float) -> None:
    MEM0_SEARCH_SECONDS.observe(seconds)


def observe_llm(seconds: float) -> None:
    LLM_SECONDS.observe(seconds)


def inc_tick(result: str) -> None:
    TICKS.labels(result).inc()
