from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class SlackClient:
    """Minimal Slack incoming webhook client."""

    def __init__(self, webhook_url: str | None = None) -> None:
        self.webhook_url = webhook_url or settings.slack_webhook_url

    @staticmethod
    def _payload_size(payload: dict[str, Any]) -> int:
        try:
            return len(json.dumps(payload, default=str, ensure_ascii=True).encode("utf-8"))
        except Exception:
            return 0

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        if not self.webhook_url:
            raise RuntimeError("Slack webhook URL is not configured")

        timeout = settings.slack_timeout_seconds
        started = time.perf_counter()
        logger.info(
            "slack request url=%s payload_bytes=%s",
            self.webhook_url,
            self._payload_size(payload),
        )
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(self.webhook_url, json=payload)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "slack response url=%s status=%s elapsed_ms=%.2f",
            self.webhook_url,
            response.status_code,
            elapsed_ms,
        )
        response.raise_for_status()
        return response

    async def send(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.webhook_url:
            logger.debug("Slack webhook URL not configured; skipping send")
            return None

        response = await self._post(payload)

        try:
            return response.json()
        except Exception:
            return {"status_code": response.status_code}


async def check_slack_connection(webhook_url: str | None = None) -> dict[str, Any]:
    client = SlackClient(webhook_url=webhook_url)
    configured = bool(client.webhook_url)
    if not configured:
        return {
            "enabled": False,
            "configured": False,
            "reachable": False,
            "last_status": "missing Slack webhook URL",
            "last_error": None,
        }

    payload = {"text": "triage-risk-agent connectivity check"}
    try:
        response = await client._post(payload)
        return {
            "enabled": True,
            "configured": True,
            "reachable": True,
            "last_status": f"reachable ({response.status_code})",
            "last_error": None,
        }
    except Exception as exc:
        logger.warning("slack connectivity check failed: %s", exc)
        return {
            "enabled": True,
            "configured": True,
            "reachable": False,
            "last_status": "unreachable",
            "last_error": str(exc),
        }
