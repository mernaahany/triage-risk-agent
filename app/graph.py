from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from functools import wraps
from typing import Any, Callable

from langgraph.graph import END, StateGraph

from app.agent.review_agent import explain_triage_context
from app.config import settings
from app.core.risk_scorer import RiskScorer
from app.core.selector import TestSelector
from app.core.service_mapper import ServiceMapper
from app.core.test_catalog import TestCatalog
from app.integrations.github_client import GitHubClient
from app.integrations.slack_client import SlackClient
from app.integrations.uipath_client import UiPathClient
from app.models import (
    ChangedFile,
    PRContext,
    RiskBand,
    SelectedTests,
    ServiceMatch,
    TriageResult,
    TriageState,
)
from app.utils.path_utils import is_docs_path, is_docs_only

logger = logging.getLogger(__name__)

github = GitHubClient()
slack = SlackClient()
uipath = UiPathClient()
service_mapper = ServiceMapper()
test_catalog = TestCatalog()
risk_scorer = RiskScorer()
selector = TestSelector(
    catalog=test_catalog,
    max_impacted_tests=settings.max_impacted_tests,
    max_changed_files_for_minimal=settings.max_changed_files_for_minimal,
)


def _snapshot(value: Any, limit: int = 2400) -> str:
    try:
        if isinstance(value, dict):
            safe = {k: _clean(v) for k, v in value.items()}
        else:
            safe = _clean(value)
        text = json.dumps(safe, default=str, ensure_ascii=True)
    except Exception:
        text = repr(value)
    if len(text) > limit:
        return text[:limit] + "...<truncated>"
    return text


def _extract_warnings(value: Any) -> list[str]:
    if isinstance(value, dict):
        warnings = value.get("warnings", [])
        if isinstance(warnings, list):
            return [str(item) for item in warnings if str(item).strip()]
    return []


def _append_warning(state: TriageState, warning: str) -> list[str]:
    warnings = list(state.get("warnings", []))
    warnings.append(warning)
    return warnings


def _clean(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if hasattr(value, "model_dump"):
        return _clean(value.model_dump())
    if hasattr(value, "__dict__"):
        return _clean(vars(value))
    return repr(value)


def trace_node(name: str):
    def decorator(fn: Callable[..., Any]):
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_wrapper(state: TriageState) -> TriageState:
                started = time.perf_counter()
                logger.info("node=%s input=%s", name, _snapshot(state))
                try:
                    output = await fn(state)
                except Exception:
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    logger.exception("node=%s failed elapsed_ms=%.2f", name, elapsed_ms)
                    raise
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                logger.info("node=%s output=%s elapsed_ms=%.2f", name, _snapshot(output), elapsed_ms)
                warnings = _extract_warnings(output)
                if warnings:
                    logger.warning("node=%s warnings=%s", name, warnings)
                return output

            return async_wrapper

        @wraps(fn)
        def sync_wrapper(state: TriageState) -> TriageState:
            started = time.perf_counter()
            logger.info("node=%s input=%s", name, _snapshot(state))
            output = fn(state)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            logger.info(
                "node=%s output=%s elapsed_ms=%.2f",
                name,
                _snapshot(output),
                elapsed_ms,
            )
            return output

        return sync_wrapper

    return decorator


def _extract_pr_context(payload: dict[str, Any]) -> tuple[str, str, int] | None:
    repo_block = payload.get("repository") or {}
    pr_block = payload.get("pull_request") or {}

    owner = payload.get("owner") or repo_block.get("owner", {}).get("login")
    repo = payload.get("repo") or repo_block.get("name")
    number = payload.get("pr_number") or pr_block.get("number")

    if owner and repo and number:
        return str(owner), str(repo), int(number)

    if isinstance(payload.get("repo"), str) and "/" in str(payload.get("repo")):
        owner_repo = str(payload["repo"])
        owner, repo = owner_repo.split("/", 1)
        if number:
            return owner, repo, int(number)

    return None


def _build_comment_body(result: TriageResult) -> str:
    tests = ", ".join(result.selected_tests.tests) or "(none)"
    services = ", ".join(match.service for match in result.impacted_services) or "none"
    review_line = f"\n**Review:** {result.review_summary}" if result.review_summary else ""
    breakdown_lines = [
        f"- `{item.service}`: `{item.score}` ({item.reason})"
        for item in result.risk_breakdown
    ]
    breakdown_block = "\n".join(breakdown_lines) if breakdown_lines else "- (none)"
    return (
        "## Triage Result\n\n"
        f"**Risk Level:** `{result.decision}`\n"
        f"**Risk Score:** `{result.risk_score}/100`\n"
        f"**Impacted Services:** {services}\n"
        f"**Selection Strategy:** `{result.selected_tests.strategy}`\n"
        f"**Selected Tests:** {tests}\n"
        f"**Risk Breakdown:**\n{breakdown_block}\n"
        f"{review_line}\n\n"
        "---\n\n"
        f"{result.summary}"
    )


def _needs_review(
    matches: list[ServiceMatch],
    files: list[ChangedFile],
    risk_score: int,
    risk_details: dict[str, Any] | None = None,
) -> bool:
    ambiguous = any(match.ambiguous or match.service == "unmapped" for match in matches)
    docs_present = any(is_docs_path(file.filename) for file in files)
    non_docs_present = any(not is_docs_path(file.filename) for file in files)
    docs_uncertain = docs_present and non_docs_present and not is_docs_only(
        [file.filename for file in files]
    )
    explanation_requested = bool(
        risk_details
        and risk_score >= settings.review_escalation_score
        and (
            risk_details.get("config_changes")
            or risk_details.get("ci_changes")
            or risk_details.get("large_pr")
        )
    )
    return ambiguous or docs_uncertain or explanation_requested


@trace_node("fetch_pr_context")
def fetch_pr_context(state: TriageState) -> TriageState:
    payload = state.get("source_payload", {})

    extracted = _extract_pr_context(payload)
    if extracted is None:
        return {
            "error": "Unable to determine GitHub PR context from payload.",
            "skip_pipeline": True,
            "warnings": _append_warning(state, "Malformed webhook payload: missing PR context."),
        }

    owner, repo, number = extracted

    warnings = list(state.get("warnings", []))
    try:
        pr = asyncio.run(github.fetch_pr(owner, repo, number))
    except Exception as exc:
        warnings.append(f"GitHub PR fetch failed: {exc}")
        return {
            "error": f"Unable to fetch PR {owner}/{repo}#{number}.",
            "skip_pipeline": True,
            "warnings": warnings,
        }

    try:
        changed_files = asyncio.run(github.fetch_changed_files(owner, repo, number))
    except Exception as exc:
        warnings.append(f"GitHub changed files fetch failed: {exc}")
        changed_files = []

    context = PRContext(
        owner=owner,
        repo=repo,
        number=number,
        title=pr.title,
        body=pr.body,
        base_sha=pr.base_sha,
        head_sha=pr.head_sha,
        source_payload=payload,
        changed_files=changed_files,
    )

    if not changed_files:
        warnings.append("PR has no changed files.")
    if not pr.head_sha:
        warnings.append("Pull request head SHA is missing; branch may have been deleted.")

    return {
        "pr_context": context,
        "skip_pipeline": False,
        "warnings": warnings,
    }


@trace_node("map_services")
def map_services(state: TriageState) -> TriageState:
    pr = state["pr_context"]
    matches = service_mapper.map_files(pr.changed_files)
    return {"service_matches": matches}


@trace_node("score_change")
def score_change(state: TriageState) -> TriageState:
    pr = state["pr_context"]
    matches = state.get("service_matches", [])
    candidate_tests = test_catalog.tests_for_services(
        [match.service for match in matches if match.service != "unmapped"]
    )
    candidate_test_ids = [test.test_id for test in candidate_tests]
    score, breakdown, risk_details = risk_scorer.score(
        matches, pr.changed_files, candidate_test_ids
    )
    return {
        "risk_score": score,
        "risk_band": risk_scorer.get_risk_band(score),
        "risk_breakdown": breakdown,
        "risk_details": risk_details,
        "needs_review": _needs_review(matches, pr.changed_files, score, risk_details),
    }


@trace_node("choose_tests")
def choose_tests(state: TriageState) -> TriageState:
    pr = state["pr_context"]
    matches = state.get("service_matches", [])
    risk_score = state.get("risk_score", 0)
    selected = selector.select(risk_score, matches, pr.changed_files)
    return {"selected_tests": selected}


@trace_node("review_edge_cases")
def review_edge_cases(state: TriageState) -> TriageState:
    if not state.get("needs_review"):
        return {"review_summary": "", "review_result": {}, "review_messages": []}

    pr = state["pr_context"]
    matches = state.get("service_matches", [])
    selected = state.get("selected_tests", SelectedTests(strategy="unknown", reason="missing"))
    prompt = (
        "Review the deterministic PR triage for edge cases only.\n"
        f"Repository: {pr.owner}/{pr.repo}\n"
        f"PR: #{pr.number}\n"
        f"Files: {[file.filename for file in pr.changed_files]}\n"
        f"Services: {[match.model_dump() for match in matches]}\n"
        f"Risk score: {state.get('risk_score', 0)}\n"
        f"Risk details: {state.get('risk_details', {})}\n"
        f"Selected tests: {selected.tests}\n"
        "Explain only ambiguity, unmapped files, or docs detection uncertainty."
    )
    review = asyncio.run(explain_triage_context(prompt))
    messages = review.get("messages", [])
    return {
        "review_summary": review.get("summary", ""),
        "review_result": review.get("decision", {}),
        "review_messages": [message.model_dump() if hasattr(message, "model_dump") else {"content": getattr(message, "content", "")} for message in messages],
    }


@trace_node("notify_slack")
def notify_slack(state: TriageState) -> TriageState:
    if not settings.slack_webhook_url:
        return {"slack_notification_sent": False, "slack_payload": {}}

    pr = state["pr_context"]
    payload = {
        "text": (
            f"PR #{pr.number} in {pr.owner}/{pr.repo} triaged as "
            f"{state.get('risk_band', RiskBand.low).value} risk."
        ),
        "risk_score": state.get("risk_score", 0),
        "selected_tests": state.get("selected_tests", SelectedTests(strategy="unknown", reason="missing", tests=[])).tests,
        "review_summary": state.get("review_summary", ""),
    }
    try:
        result = asyncio.run(slack.send(payload))
        return {
            "slack_notification_sent": result is not None,
            "slack_payload": payload,
        }
    except Exception as exc:
        warnings = _append_warning(state, f"Slack notification failed: {exc}")
        return {
            "slack_notification_sent": False,
            "slack_payload": payload,
            "warnings": warnings,
        }


@trace_node("send_to_uipath")
def send_to_uipath(state: TriageState) -> TriageState:
    if not settings.uipath_trigger_url or not settings.auto_execute:
        return {"uipath_triggered": False, "uipath_payload": {}}

    triage_result = _build_result(state)
    payload = triage_result.model_dump()
    try:
        result = asyncio.run(uipath.send_triage_result(payload))
        return {
            "uipath_triggered": result is not None,
            "uipath_payload": payload,
        }
    except Exception as exc:
        warnings = _append_warning(state, f"UiPath trigger failed: {exc}")
        return {
            "uipath_triggered": False,
            "uipath_payload": payload,
            "warnings": warnings,
        }


@trace_node("summarize_result")
def summarize_result(state: TriageState) -> TriageState:
    if state.get("error"):
        return {
            "error": state["error"],
            "summary": state["error"],
            "result": None,
            "warnings": list(state.get("warnings", [])),
        }

    if state.get("skip_pipeline"):
        return {
            "skip_pipeline": True,
            "summary": state.get("summary", "Skipped triage."),
            "result": None,
            "warnings": list(state.get("warnings", [])),
        }

    if "pr_context" not in state:
        return {
            "summary": state.get("summary", "Skipped triage."),
            "result": None,
            "warnings": list(state.get("warnings", [])),
        }

    pr = state["pr_context"]
    matches = state.get("service_matches", [])
    score = state.get("risk_score", 0)
    risk_band = state.get("risk_band", RiskBand.low)
    breakdown = state.get("risk_breakdown", [])
    selected = state.get("selected_tests", SelectedTests(strategy="unknown", reason="missing", tests=[]))
    review_summary = state.get("review_summary") or None
    triage_result = TriageResult(
        pr_number=pr.number,
        repo=f"{pr.owner}/{pr.repo}",
        impacted_services=matches,
        risk_score=score,
        risk_band=risk_band,
        risk_breakdown=breakdown,
        selected_tests=selected,
        decision=risk_scorer.classify(score),
        evidence={
            "changed_files_count": len(pr.changed_files),
            "changed_files": [file.model_dump() for file in pr.changed_files],
            "impacted_services": [match.model_dump() for match in matches],
            "review_needed": bool(state.get("needs_review")),
            "risk_details": state.get("risk_details", {}),
            "warnings": list(state.get("warnings", [])),
        },
        review_summary=review_summary,
        review_result=state.get("review_result") or None,
        github_comment_url=None,
        slack_notification_sent=bool(state.get("slack_notification_sent")),
        uipath_triggered=bool(state.get("uipath_triggered")),
        summary=(
            f"PR #{pr.number} in {pr.owner}/{pr.repo}: {risk_scorer.classify(score)} risk "
            f"({score}/100), {len(matches)} impacted services, {len(selected.tests)} selected tests."
        ),
    )

    logger.info(
        "decision=%s risk_score=%s selected_tests=%s",
        triage_result.decision,
        triage_result.risk_score,
        triage_result.selected_tests.tests,
    )

    comment_body = _build_comment_body(triage_result)
    github_comment_url = None
    try:
        comment = asyncio.run(
            github.post_comment(pr.owner, pr.repo, pr.number, comment_body)
        )
        github_comment_url = comment.html_url
    except Exception as exc:
        warnings = _append_warning(state, f"GitHub comment failed: {exc}")
        logger.warning("Failed to post GitHub comment: %s", exc)
        triage_result.github_comment_url = None
        return {
            "comment_body": comment_body,
            "github_comment_url": "",
            "warnings": warnings,
            "result": triage_result,
        }

    triage_result.github_comment_url = github_comment_url

    return {
        "comment_body": comment_body,
        "github_comment_url": github_comment_url or "",
        "result": triage_result,
        "warnings": list(state.get("warnings", [])),
    }


def _build_result(state: TriageState) -> TriageResult:
    pr = state["pr_context"]
    matches = state.get("service_matches", [])
    score = state.get("risk_score", 0)
    risk_band = state.get("risk_band", RiskBand.low)
    breakdown = state.get("risk_breakdown", [])
    selected = state.get("selected_tests", SelectedTests(strategy="unknown", reason="missing", tests=[]))
    return TriageResult(
        pr_number=pr.number,
        repo=f"{pr.owner}/{pr.repo}",
        impacted_services=matches,
        risk_score=score,
        risk_band=risk_band,
        risk_breakdown=breakdown,
        selected_tests=selected,
        decision=risk_scorer.classify(score),
        evidence={
            "risk_details": state.get("risk_details", {}),
            "warnings": list(state.get("warnings", [])),
        },
        summary="",
        review_result=state.get("review_result") or None,
    )


def _should_map(state: TriageState) -> str:
    return "continue" if not state.get("skip_pipeline") else "summarize"


def _should_review(state: TriageState) -> str:
    return "review" if state.get("needs_review") else "continue"


def _should_notify_slack(state: TriageState) -> str:
    return "notify" if settings.slack_webhook_url else "continue"


def _should_send_uipath(state: TriageState) -> str:
    return "send" if settings.uipath_trigger_url and settings.auto_execute else "continue"


def build_graph() -> StateGraph:
    graph = StateGraph(TriageState)
    graph.add_node("fetch_pr_context", fetch_pr_context)
    graph.add_node("map_services", map_services)
    graph.add_node("score_change", score_change)
    graph.add_node("choose_tests", choose_tests)
    graph.add_node("review_edge_cases", review_edge_cases)
    graph.add_node("notify_slack", notify_slack)
    graph.add_node("send_to_uipath", send_to_uipath)
    graph.add_node("summarize_result", summarize_result)

    graph.set_entry_point("fetch_pr_context")
    graph.add_conditional_edges(
        "fetch_pr_context",
        _should_map,
        {"continue": "map_services", "summarize": "summarize_result"},
    )
    graph.add_edge("map_services", "score_change")
    graph.add_edge("score_change", "choose_tests")
    graph.add_conditional_edges(
        "choose_tests",
        _should_review,
        {"review": "review_edge_cases", "continue": "notify_slack"},
    )
    graph.add_conditional_edges(
        "review_edge_cases",
        _should_notify_slack,
        {"notify": "notify_slack", "continue": "send_to_uipath"},
    )
    graph.add_conditional_edges(
        "notify_slack",
        _should_send_uipath,
        {"send": "send_to_uipath", "continue": "summarize_result"},
    )
    graph.add_edge("send_to_uipath", "summarize_result")
    graph.add_edge("summarize_result", END)
    logger.info("Built PR triage graph")
    return graph.compile()


graph = build_graph()

__all__ = ["graph", "build_graph"]
