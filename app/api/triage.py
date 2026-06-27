from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException

from app.graph import graph

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/triage/run")
async def triage_run(payload: dict) -> dict:
    """Run triage workflow for a PR (manual endpoint).

    Accepts owner, repo, and pr_number and runs the triage workflow.
    This endpoint allows manual/on-demand triage without GitHub webhooks.

    Args:
        payload: JSON with owner, repo, pr_number.

    Returns:
        JSON response with triage result and UiPath execution status.
    """
    logger.info(f"Manual triage request: {payload}")

    required_fields = ("owner", "repo", "pr_number")
    missing = [field for field in required_fields if field not in payload]
    if missing:
        raise HTTPException(
            status_code=400, detail=f"Missing field: {', '.join(missing)}"
        )

    try:
        result_state = await asyncio.to_thread(
            graph.invoke,
            {
                "source_payload": payload,
                "trigger_source": "manual",
                "event_name": "manual",
            },
        )
    except Exception as exc:
        logger.error("Triage workflow failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Triage failed: {exc}") from exc

    if result_state.get("error"):
        raise HTTPException(status_code=400, detail=str(result_state["error"]))

    triage_result = result_state.get("result")
    if triage_result is None:
        return {
            "ok": True,
            "ignored": result_state.get("summary", "Skipped triage."),
        }

    logger.info(
        "Triage completed: %s risk for PR #%s",
        triage_result.decision,
        triage_result.pr_number,
    )

    return {
        "ok": True,
        "triage_result": triage_result.model_dump(),
    }
