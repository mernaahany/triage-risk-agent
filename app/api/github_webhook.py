from __future__ import annotations

import asyncio
import hashlib
import logging
import hmac

from fastapi import APIRouter, Header, HTTPException, Request

from app.config import settings
from app.graph import graph

logger = logging.getLogger(__name__)
router = APIRouter()


def _verify_github_signature(payload: bytes, signature: str | None) -> bool:
    secret = settings.github_webhook_secret
    if not secret:
        return True
    if not signature:
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


@router.post("/webhook/github")
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    """Handle GitHub PR webhook events.

    Accepts GitHub webhook payloads for PR events and runs the triage workflow.

    Args:
        request: FastAPI request with JSON payload.
        x_github_event: GitHub event type header.

    Returns:
        JSON response with triage result and UiPath execution status.
    """
    raw_body = await request.body()
    if not _verify_github_signature(raw_body, x_hub_signature_256):
        logger.warning("GitHub webhook signature verification failed")
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")

    payload = await request.json()
    if x_github_event != "pull_request":
        return {"ok": True, "ignored": x_github_event}

    action = payload.get("action")
    if action not in {"opened", "reopened", "synchronize", "edited"}:
        return {"ok": True, "ignored_action": action}

    try:
        result_state = await asyncio.to_thread(
            graph.invoke,
            {
                "source_payload": payload,
                "trigger_source": "github_webhook",
            },
        )
    except Exception as exc:
        logger.error("Triage workflow failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Triage failed: {exc}") from exc

    if result_state.get("error"):
        raise HTTPException(status_code=400, detail=str(result_state["error"]))

    if result_state.get("skip_pipeline"):
        return {"ok": True, "ignored": result_state.get("summary", "ignored")}

    triage_result = result_state.get("result")
    if triage_result is None:
        raise HTTPException(status_code=500, detail="Triage completed without a result.")

    logger.info(
        "Triage completed: %s risk for PR #%s",
        triage_result.decision,
        triage_result.pr_number,
    )

    return {
        "ok": True,
        "triage_result": triage_result.model_dump(),
    }
