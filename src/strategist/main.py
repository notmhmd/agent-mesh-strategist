from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import UTC, datetime
from typing import Any

import litellm
import psycopg2
from psycopg2 import errors as pg_errors
import redis
from dotenv import load_dotenv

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


def _completion_kwargs(model: str) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a market intelligence strategist. Reply with ONLY a JSON object "
                    "with exactly these keys: "
                    "regime (string, short label for the current market regime), "
                    "sentiment_score (number from -1 to 1 inclusive), "
                    "summary (string, 2-4 sentences), "
                    "regime_multiplier (number from 0 to 1.5 inclusive, position-sizing tilt). "
                    "No markdown or extra keys."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Summarize the prevailing market regime and narrative for a systematic "
                    "trading stack. Use general knowledge only; you do not have a live price feed."
                ),
            },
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


def run_llm(model: str) -> dict[str, Any]:
    kwargs = _completion_kwargs(model)
    response = litellm.completion(**kwargs)
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("Empty LLM response")
    return _parse_payload(content.strip())


def persist_postgres(payload: dict[str, Any]) -> None:
    sql = (
        "INSERT INTO market_intelligence "
        "(regime, sentiment_score, regime_multiplier, summary, source) "
        "VALUES (%s, %s, %s, %s, %s)"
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
                        "LLM",
                    ),
                )
            conn.commit()
    except pg_errors.UndefinedTable as e:
        logger.error(
            "Postgres table market_intelligence is missing; skipping insert: %s",
            e,
        )
    except psycopg2.Error:
        raise


def persist_redis(r: redis.Redis, payload: dict[str, Any]) -> None:
    body = {
        **payload,
        "created_at": datetime.now(UTC).isoformat(),
    }
    r.setex("strategist:latest", 3600, json.dumps(body, separators=(",", ":")))


def tick(model: str, r: redis.Redis) -> None:
    payload = run_llm(model)
    persist_postgres(payload)
    persist_redis(r, payload)
    logger.info(
        "Strategist tick ok regime=%s sentiment=%.3f mult=%.3f",
        payload["regime"],
        payload["sentiment_score"],
        payload["regime_multiplier"],
    )


def main() -> None:
    _configure_llm_env()
    interval = int(os.getenv("STRATEGIST_INTERVAL_SEC", "120"))
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    r = _redis_client()

    logger.info(
        "Strategist starting model=%s interval_sec=%s (no execution / no broker APIs)",
        model,
        interval,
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
