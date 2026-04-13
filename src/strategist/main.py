from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import UTC, datetime
from typing import Any

import litellm
import psycopg2
from psycopg2 import errors as pg_errors
import redis
from dotenv import load_dotenv

from . import mem0_client
from . import metrics_export
from . import otel_tracing

try:
    from opentelemetry import trace as otel_trace
except ImportError:
    otel_trace = None  # type: ignore[assignment, misc]

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("strategist")


def _configure_llm_env() -> None:
    """Prefer OPENAI_API_KEY; fall back to LITELLM_API_KEY for OpenAI-compatible setups."""
    if not os.getenv("OPENAI_API_KEY") and os.getenv("LITELLM_API_KEY"):
        os.environ["OPENAI_API_KEY"] = os.environ["LITELLM_API_KEY"]


def _redis_client() -> redis.Redis:
    host = os.getenv("REDIS_HOST", "localhost")
    port = int(os.getenv("REDIS_PORT", "6379"))
    db = int(os.getenv("REDIS_DB", "0"))
    return redis.Redis(host=host, port=port, db=db, decode_responses=True)


def _pg_connect():
    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", ""),
        dbname=os.getenv("POSTGRES_DB", "postgres"),
    )


def _completion_kwargs(model: str, memory_context: str) -> dict[str, Any]:
    sys_content = (
        "You are a market intelligence strategist. Use prior shared memory when relevant "
        "to stay consistent with learned trends. Reply with ONLY a JSON object "
        "with exactly these keys: "
        "regime (string, short label for the current market regime), "
        "sentiment_score (number from -1 to 1 inclusive), "
        "summary (string, 2-4 sentences), "
        "regime_multiplier (number from 0 to 1.5 inclusive, position-sizing tilt). "
        "No markdown or extra keys."
    )
    if memory_context.strip():
        cap = int(os.getenv("MEM0_CONTEXT_MAX_CHARS", "4000"))
        sys_content += (
            "\n\n--- Prior memory (Mem0 / team learning; may be incomplete) ---\n"
            + memory_context.strip()[:cap]
        )
    user_content = (
        "Update your view of the prevailing market regime and narrative for a systematic "
        "trading stack. Incorporate memory when it helps; revise when the narrative shifts. "
        "You do not have a live price feed—infer cautiously."
    )
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": user_content},
        ],
        "response_format": {"type": "json_object"},
    }
    if model.startswith("ollama/"):
        base = os.getenv("OLLAMA_BASE_URL")
        if base:
            kwargs["api_base"] = base.rstrip("/")
    return kwargs


def _parse_payload(content: str) -> dict[str, Any]:
    data = json.loads(content)
    required = ("regime", "sentiment_score", "summary", "regime_multiplier")
    missing = [k for k in required if k not in data]
    if missing:
        raise ValueError(f"LLM JSON missing keys: {missing}")
    regime = str(data["regime"])
    summary = str(data["summary"])
    sentiment = float(data["sentiment_score"])
    mult = float(data["regime_multiplier"])
    if not -1.0 <= sentiment <= 1.0:
        raise ValueError("sentiment_score must be between -1 and 1")
    if not 0.0 <= mult <= 1.5:
        raise ValueError("regime_multiplier must be between 0 and 1.5")
    return {
        "regime": regime,
        "sentiment_score": sentiment,
        "summary": summary,
        "regime_multiplier": mult,
    }


def run_llm(model: str, memory_context: str) -> dict[str, Any]:
    kwargs = _completion_kwargs(model, memory_context)
    kwargs["timeout"] = float(os.getenv("LITELLM_REQUEST_TIMEOUT_SEC", "45"))
    response = litellm.completion(**kwargs)
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("Empty LLM response")
    return _parse_payload(content.strip())


def persist_postgres(payload: dict[str, Any]) -> int | None:
    sql = (
        "INSERT INTO market_intelligence "
        "(regime, sentiment_score, regime_multiplier, summary, source) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id"
    )
    try:
        with _pg_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        payload["regime"],
                        payload["sentiment_score"],
                        payload["regime_multiplier"],
                        payload["summary"],
                        "LLM+Mem0" if mem0_client.mem0_configured() else "LLM",
                    ),
                )
                row = cur.fetchone()
            conn.commit()
            return int(row[0]) if row else None
    except pg_errors.UndefinedTable as e:
        logger.error(
            "Postgres table market_intelligence is missing; skipping insert: %s",
            e,
        )
        return None
    except psycopg2.Error:
        raise


def publish_mi_notify(r: redis.Redis, mi_id: int) -> None:
    """Wake signal-agent immediately (Redis pub/sub; sub-second path to execution)."""
    ch = os.getenv("MI_NOTIFY_CHANNEL", "mesh:mi:new")
    try:
        r.publish(ch, str(mi_id))
        # Operator visibility (dashboard): last MI id + wall time of notify
        r.setex("mesh:mi:last_id", 86400, str(mi_id))
        r.setex("mesh:mi:last_notify_unix", 86400, str(int(time.time())))
    except Exception as e:
        logger.warning("Redis PUBLISH %s failed: %s", ch, e)


def persist_redis(r: redis.Redis, payload: dict[str, Any]) -> None:
    body = {
        **payload,
        "created_at": datetime.now(UTC).isoformat(),
        "mem0": mem0_client.mem0_configured(),
    }
    r.setex("strategist:latest", 3600, json.dumps(body, separators=(",", ":")))


def tick(model: str, r: redis.Redis) -> None:
    tr = otel_tracing.get_tracer(__name__)
    try:
        with tr.start_as_current_span("strategist.tick"):
            q = os.getenv(
                "MEM0_SEARCH_QUERY",
                "market regime sentiment systematic trading lessons trends",
            )
            if mem0_client.mem0_configured():
                with tr.start_as_current_span("mem0.search"):
                    t_mem0 = time.perf_counter()
                    memory_context = mem0_client.search_prior_context(q)
                    metrics_export.observe_mem0_search(time.perf_counter() - t_mem0)
            else:
                memory_context = ""
            with tr.start_as_current_span("litellm.completion"):
                t_llm = time.perf_counter()
                payload = run_llm(model, memory_context)
                metrics_export.observe_llm(time.perf_counter() - t_llm)
            mi_id = persist_postgres(payload)
            persist_redis(r, payload)
            if mi_id is not None:
                if otel_trace is not None:
                    sp = otel_trace.get_current_span()
                    if sp.is_recording():
                        sp.set_attribute("market_intelligence.id", mi_id)
                publish_mi_notify(r, mi_id)

            def _mem0_bg() -> None:
                try:
                    mem0_client.add_insight_memory(payload)
                except Exception:
                    logger.exception("Mem0 insight store failed")

            threading.Thread(target=_mem0_bg, daemon=True).start()

            logger.info(
                "Strategist tick ok regime=%s sentiment=%.3f mult=%.3f mem0=%s",
                payload["regime"],
                payload["sentiment_score"],
                payload["regime_multiplier"],
                mem0_client.mem0_configured(),
            )
            metrics_export.inc_tick("success")
    except Exception:
        metrics_export.inc_tick("error")
        raise


def main() -> None:
    metrics_export.start_metrics_server()
    otel_tracing.init_otel("agent-mesh-strategist")
    _configure_llm_env()
    interval = int(os.getenv("STRATEGIST_INTERVAL_SEC", "45"))
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    r = _redis_client()

    logger.info(
        "Strategist (self-sufficient loop) model=%s interval_sec=%s mem0=%s — "
        "insights feed shared memory; no broker APIs.",
        model,
        interval,
        mem0_client.mem0_configured(),
    )

    while True:
        try:
            tick(model, r)
        except KeyboardInterrupt:
            logger.info("Stopping.")
            sys.exit(0)
        except Exception:
            logger.exception("Strategist tick failed")
        time.sleep(interval)


if __name__ == "__main__":
    main()
