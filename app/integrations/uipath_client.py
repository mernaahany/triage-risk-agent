from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class UiPathClient:
    """UiPath Test Manager integration client.

    Sends triage results to UiPath if trigger URL is configured.
    UiPath is treated as a test catalog source and optional execution target,
    not as the primary triage trigger.
    """

    def __init__(self, trigger_url: str | None = None) -> None:
        """Initialize UiPath client.

        Args:
            trigger_url: Optional override for webhook URL. Defaults to config value.
        """
        self.trigger_url = trigger_url or settings.uipath_trigger_url
        self.auto_execute = settings.auto_execute

    @staticmethod
    def _payload_size(payload: dict[str, Any]) -> int:
        try:
            return len(json.dumps(payload, default=str, ensure_ascii=True).encode("utf-8"))
        except Exception:
            return 0

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        if not self.trigger_url:
            raise RuntimeError("UiPath trigger URL is not configured")

        started = time.perf_counter()
        logger.info(
            "uipath request url=%s payload_bytes=%s",
            self.trigger_url,
            self._payload_size(payload),
        )
        async with httpx.AsyncClient(timeout=settings.uipath_timeout_seconds) as client:
            response = await client.post(self.trigger_url, json=payload)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "uipath response url=%s status=%s elapsed_ms=%.2f",
            self.trigger_url,
            response.status_code,
            elapsed_ms,
        )
        response.raise_for_status()
        return response

    async def send_triage_result(
        self, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Send triage result to UiPath if configured.

        Only sends if:
        1. trigger_url is configured
        2. auto_execute is True OR this is explicitly requested

        Args:
            payload: Triage result JSON payload.

        Returns:
            Response from UiPath webhook, or None if not configured.

        Raises:
            httpx.HTTPStatusError: If API call fails (caller should handle).
        """
        if not self.trigger_url:
            logger.debug("UiPath trigger URL not configured; skipping send")
            return None

        if not self.auto_execute:
            logger.debug("auto_execute=False; not sending to UiPath")
            return None

        logger.info(f"Sending triage result to UiPath: {self.trigger_url}")
        response = await self._post(payload)

        try:
            result = response.json()
            logger.info("UiPath response: %s", result)
            return result
        except Exception as exc:
            logger.warning("Could not parse UiPath response as JSON: %s", exc)
            return {"status_code": response.status_code}

    async def check_test_execution_status(
        self, execution_id: str
    ) -> dict[str, Any] | None:
        """Check status of test execution in UiPath (placeholder for future use).

        Args:
            execution_id: Execution ID from UiPath.

        Returns:
            Execution status, or None if not implemented.
        """
        # Placeholder for future enhancement
        logger.debug(f"Checking execution status for {execution_id} (not implemented)")
        return None


async def check_uipath_connection(trigger_url: str | None = None) -> dict[str, Any]:
    client = UiPathClient(trigger_url=trigger_url)
    configured = bool(client.trigger_url)
    if not configured:
        return {
            "enabled": False,
            "configured": False,
            "reachable": False,
            "last_status": "missing UiPath trigger URL",
            "last_error": None,
        }

    payload = {"diagnostic": True, "source": "triage-risk-agent"}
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
        logger.warning("uipath connectivity check failed: %s", exc)
        return {
            "enabled": True,
            "configured": True,
            "reachable": False,
            "last_status": "unreachable",
            "last_error": str(exc),
        }
