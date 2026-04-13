"""Mem0 OSS REST client — shared memory for cross-agent learning (optional)."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("strategist.mem0")


def _headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    key = os.getenv("MEM0_API_KEY") or os.getenv("ADMIN_API_KEY")
    if key:
        h["X-API-Key"] = key
    return h


def mem0_configured() -> bool:
    return bool(os.getenv("MEM0_BASE_URL", "").strip())


def _search_timeout() -> float:
    return float(os.getenv("MEM0_SEARCH_TIMEOUT_SEC", "8"))


def _write_timeout() -> float:
    return float(os.getenv("MEM0_WRITE_TIMEOUT_SEC", "12"))


def search_prior_context(
    query: str,
    *,
    user_id: str | None = None,
    limit: int = 8,
) -> str:
    """Retrieve text snippets from Mem0 search (feeds LLM for trend continuity)."""
    base = os.getenv("MEM0_BASE_URL", "").rstrip("/")
    if not base:
        return ""
    uid = user_id or os.getenv("MEM0_USER_ID", "agent-mesh")
    url = f"{base}/search"
    body: dict[str, Any] = {"query": query, "user_id": uid, "limit": limit}
    aid = os.getenv("MEM0_AGENT_ID")
    if aid:
        body["agent_id"] = aid
    try:
        with httpx.Client(timeout=_search_timeout()) as client:
            r = client.post(url, json=body, headers=_headers())
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        logger.warning("Mem0 search failed (continuing without memory): %s", e)
        return ""
    return _format_search_results(data)


def _format_search_results(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, dict):
        if "results" in data and isinstance(data["results"], list):
            lines = []
            for item in data["results"][:12]:
                if isinstance(item, dict):
                    mem = item.get("memory") or item.get("text") or item.get("content")
                    if mem:
                        lines.append(str(mem))
                    else:
                        lines.append(json.dumps(item, default=str)[:500])
                else:
                    lines.append(str(item)[:500])
            return "\n---\n".join(lines) if lines else ""
        return json.dumps(data, default=str)[:6000]
    return str(data)[:6000]


def add_insight_memory(
    payload: dict[str, Any],
    *,
    user_id: str | None = None,
) -> None:
    """Store structured insight so other agents can search trends later."""
    base = os.getenv("MEM0_BASE_URL", "").rstrip("/")
    if not base:
        return
    uid = user_id or os.getenv("MEM0_USER_ID", "agent-mesh")
    text = (
        f"[market_intel] regime={payload.get('regime')} "
        f"sentiment={payload.get('sentiment_score')} "
        f"mult={payload.get('regime_multiplier')} | {payload.get('summary')}"
    )
    url = f"{base}/memories"
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": text}],
        "user_id": uid,
    }
    aid = os.getenv("MEM0_AGENT_ID")
    if aid:
        body["agent_id"] = aid
    run_id = os.getenv("MEM0_RUN_ID")
    if run_id:
        body["run_id"] = run_id
    try:
        with httpx.Client(timeout=_write_timeout()) as client:
            r = client.post(url, json=body, headers=_headers())
            r.raise_for_status()
        logger.info("Mem0 memory stored (%s chars)", len(text))
    except Exception as e:
        logger.warning("Mem0 add memory failed: %s", e)
