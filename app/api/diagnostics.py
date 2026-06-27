from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.agent.review_agent import explain_triage_context, review_agent_status
from app.graph import graph
from app.integrations.github_client import check_github_connection
from app.integrations.slack_client import check_slack_connection
from app.integrations.uipath_client import check_uipath_connection

logger = logging.getLogger(__name__)
router = APIRouter()


class ReviewDiagnosticsRequest(BaseModel):
    prompt: str | None = Field(
        default=None,
        description="Optional prompt to send to the review agent.",
    )


def _graph_diagnostics() -> dict[str, Any]:
    graph_view = graph.get_graph()
    nodes = sorted(graph_view.nodes.keys())
    edges = [
        {
            "source": edge.source,
            "target": edge.target,
            "conditional": edge.conditional,
            "branch": edge.data,
        }
        for edge in graph_view.edges
    ]
    conditional_branches: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        if edge["conditional"]:
            conditional_branches.setdefault(edge["source"], []).append(
                {"branch": edge["branch"], "target": edge["target"]}
            )
    return {
        "nodes": nodes,
        "edges": edges,
        "conditional_branches": conditional_branches,
        "health": {
            "compiled": True,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "conditional_edge_count": sum(1 for edge in edges if edge["conditional"]),
            "has_review_node": "review_edge_cases" in nodes,
            "entry_node": "fetch_pr_context" if "fetch_pr_context" in nodes else None,
            "terminal_node": "summarize_result" if "summarize_result" in nodes else None,
        },
    }


async def _llm_diagnostics(prompt: str | None = None) -> dict[str, Any]:
    status = review_agent_status()
    test_invocation_status: dict[str, Any] = {
        "enabled": status["enabled"],
        "ok": False,
        "last_status": "disabled" if not status["enabled"] else "not_invoked",
        "last_error": None,
    }
    summary = ""
    decision: dict[str, Any] = {}
    messages: list[str] = []

    if status["enabled"]:
        test_prompt = prompt or (
            "Return valid JSON with keys ambiguous, reason, action for a PR review check."
        )
        try:
            review = await explain_triage_context(test_prompt)
            summary = str(review.get("summary", ""))
            decision = dict(review.get("decision", {}))
            messages = [
                getattr(message, "content", str(message))
                for message in review.get("messages", [])
            ]
            test_invocation_status = {
                "enabled": True,
                "ok": not summary.startswith("LLM review failed:"),
                "last_status": "invoked",
                "last_error": None if not summary.startswith("LLM review failed:") else summary,
            }
        except Exception as exc:
            logger.exception("llm diagnostics failed")
            summary = f"LLM review failed: {exc}"
            test_invocation_status = {
                "enabled": True,
                "ok": False,
                "last_status": "failed",
                "last_error": str(exc),
            }

    return {
        "status": status,
        "test_invocation_status": test_invocation_status,
        "summary": summary,
        "decision": decision,
        "messages": messages,
    }


async def verify_system() -> dict[str, Any]:
    github_status = await check_github_connection()
    llm_status = await _llm_diagnostics()
    slack_status = await check_slack_connection()
    uipath_status = await check_uipath_connection()
    return {
        "github": github_status,
        "llm": llm_status,
        "slack": slack_status,
        "uipath": uipath_status,
    }


@router.get("/diagnostics/graph")
async def graph_diagnostics() -> dict[str, Any]:
    status = _graph_diagnostics()
    logger.info(
        "graph diagnostics nodes=%s edges=%s conditional_edges=%s",
        status["health"]["node_count"],
        status["health"]["edge_count"],
        status["health"]["conditional_edge_count"],
    )
    return {"ok": True, "status": status}


@router.get("/diagnostics/llm")
async def llm_diagnostics() -> dict[str, Any]:
    report = await _llm_diagnostics()
    logger.info(
        "llm diagnostics enabled=%s model=%s tool_count=%s",
        report["status"]["enabled"],
        report["status"]["model"],
        report["status"]["tool_count"],
    )
    return {"ok": True, **report}


@router.post("/diagnostics/llm")
async def run_llm_diagnostics(payload: ReviewDiagnosticsRequest) -> dict[str, Any]:
    """Run a small review-agent prompt to verify LLM and tool wiring."""
    report = await _llm_diagnostics(payload.prompt)
    logger.info(
        "llm diagnostics complete enabled=%s ok=%s",
        report["status"]["enabled"],
        report["test_invocation_status"]["ok"],
    )
    return {"ok": report["test_invocation_status"]["ok"], **report}


@router.get("/diagnostics/integrations")
async def integrations_diagnostics() -> dict[str, Any]:
    report = await verify_system()
    logger.info(
        "integration diagnostics github=%s slack=%s uipath=%s",
        report["github"]["reachable"],
        report["slack"]["reachable"],
        report["uipath"]["reachable"],
    )
    return {"ok": True, "status": report}
