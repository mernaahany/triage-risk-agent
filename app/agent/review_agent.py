from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, ValidationError

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from app.config import settings
from app.tools import (
    get_tests_for_services,
    map_files_to_services,
    score_risk,
    select_minimal_test_set,
)

logger = logging.getLogger(__name__)

TOOLS = [
    map_files_to_services,
    get_tests_for_services,
    score_risk,
    select_minimal_test_set,
]

llm = None
if settings.openrouter_api_key:
    llm = ChatOpenAI(
        model=settings.openrouter_model,
        api_key=settings.openrouter_api_key,
        base_url=settings.openrouter_base_url,
        temperature=0.1,
        max_completion_tokens=settings.openrouter_max_completion_tokens,
        default_headers={
            "HTTP-Referer": settings.openrouter_site_url or "http://localhost",
            "X-OpenRouter-Title": settings.openrouter_app_name,
        },
    ).bind_tools(TOOLS)

tool_node = ToolNode(TOOLS)


class ReviewState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ambiguous: bool
    reason: str
    action: Literal["none", "review", "escalate"]


def _review_system_prompt() -> SystemMessage:
    return SystemMessage(
        content=(
            "You are a PR triage review assistant. "
            "Use tools only when needed to verify deterministic outputs. "
            "Never invent services, scores, or tests. "
            "Prefer deterministic results as the source of truth. "
            "Return a single JSON object only, with exactly these keys: ambiguous, reason, action. "
            "ambiguous must be true or false. "
            "reason must be a short string. "
            "action must be one of: none, review, escalate. "
            "Do not add markdown, code fences, extra keys, or any prose. "
            "Do not ask for more information. "
            "If the evidence is incomplete, set ambiguous=true and action=review."
        )
    )


def _default_decision(
    reason: str,
    action: Literal["none", "review", "escalate"] = "none",
    ambiguous: bool = False,
) -> ReviewDecision:
    return ReviewDecision(ambiguous=ambiguous, reason=reason, action=action)


def _parse_decision(text: str) -> ReviewDecision:
    return ReviewDecision.model_validate_json(text.strip())


def _decision_summary(decision: ReviewDecision) -> str:
    status = "Ambiguous" if decision.ambiguous else "Not ambiguous"
    return f"{status}: {decision.reason} (action={decision.action})"


async def _invoke_review(prompt: str) -> list[BaseMessage]:
    if REVIEW_GRAPH is None:
        return [AIMessage(content="LLM reviewer disabled because OPENROUTER_API_KEY is missing; no ambiguity review was performed.")]

    result = await REVIEW_GRAPH.ainvoke(
        {
            "messages": [
                HumanMessage(content=prompt),
            ]
        }
    )
    return result.get("messages", [])


async def _repair_decision(
    prompt: str, bad_output: str, error: ValidationError
) -> tuple[ReviewDecision, list[BaseMessage]]:
    repair_prompt = (
        "Your previous answer was invalid for this JSON schema.\n"
        "Return only a single JSON object with exactly these keys: ambiguous, reason, action.\n"
        "Do not add markdown, code fences, extra keys, or prose.\n"
        "If evidence is incomplete, set ambiguous=true and action=review.\n"
        f"Original prompt:\n{prompt}\n"
        f"Invalid output:\n{bad_output}\n"
        f"Validation error:\n{error}\n"
    )
    messages = await _invoke_review(repair_prompt)
    final_message = messages[-1] if messages else AIMessage(content="No review output produced.")
    return _parse_decision(str(getattr(final_message, "content", ""))), messages


async def call_model(state: ReviewState) -> dict[str, list[BaseMessage]]:
    if llm is None:
        return {
            "messages": [
                AIMessage(
                    content=(
                        "LLM reviewer disabled because OPENROUTER_API_KEY is missing; "
                        "deterministic triage remains the source of truth."
                    )
                )
            ]
        }

    response = await llm.ainvoke([_review_system_prompt(), *state["messages"]])
    return {"messages": [response]}


def should_continue(state: ReviewState) -> str:
    last = state["messages"][-1]
    if getattr(last, "tool_calls", None):
        return "tools"
    return END


def build_review_graph():
    graph = StateGraph(ReviewState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", tool_node)
    graph.set_entry_point("agent")
    graph.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile()


REVIEW_GRAPH = build_review_graph() if llm is not None else None


def review_agent_status() -> dict[str, Any]:
    """Return a lightweight status snapshot for diagnostics."""
    return {
        "enabled": REVIEW_GRAPH is not None,
        "function_calling_enabled": REVIEW_GRAPH is not None,
        "provider": "openrouter" if settings.openrouter_api_key else None,
        "model": settings.openrouter_model if settings.openrouter_api_key else None,
        "max_completion_tokens": (
            settings.openrouter_max_completion_tokens if settings.openrouter_api_key else None
        ),
        "tool_count": len(TOOLS),
        "bound_tools": [tool.name for tool in TOOLS],
    }


async def explain_triage_context(prompt: str) -> dict[str, Any]:
    if REVIEW_GRAPH is None:
        message = (
            "LLM reviewer disabled because OPENROUTER_API_KEY is missing; "
            "no ambiguity review was performed."
        )
        logger.info("review_agent disabled model=%s", settings.openrouter_model)
        return {
            "summary": message,
            "decision": _default_decision(message).model_dump(),
            "messages": [AIMessage(content=message)],
        }

    logger.info(
        "review_agent start provider=openrouter model=%s max_completion_tokens=%s tools=%s prompt_chars=%s",
        settings.openrouter_model,
        settings.openrouter_max_completion_tokens,
        len(TOOLS),
        len(prompt),
    )
    try:
        messages = await _invoke_review(prompt)
    except Exception as exc:
        logger.exception("review_agent failed")
        message = f"LLM review failed: {exc}"
        return {
            "summary": message,
            "decision": _default_decision(message, action="none").model_dump(),
            "messages": [AIMessage(content=message)],
        }
    final_message = messages[-1] if messages else AIMessage(content="No review output produced.")
    content = getattr(final_message, "content", "")
    try:
        decision = _parse_decision(str(content))
    except ValidationError as exc:
        logger.warning("review_agent invalid decision schema; retrying once")
        try:
            decision, repair_messages = await _repair_decision(prompt, str(content), exc)
            messages = messages + repair_messages
        except ValidationError as repair_exc:
            logger.exception("review_agent repair failed")
            message = f"LLM review failed: invalid decision schema ({repair_exc})"
            return {
                "summary": message,
                "decision": _default_decision(message).model_dump(),
                "messages": messages or [AIMessage(content=message)],
            }
    logger.info(
        "review_agent complete messages=%s tool_calls=%s",
        len(messages),
        sum(1 for message in messages if getattr(message, "tool_calls", None)),
    )
    logger.info(
        "review_agent decision ambiguous=%s action=%s reason=%s",
        decision.ambiguous,
        decision.action,
        decision.reason,
    )
    return {
        "summary": _decision_summary(decision),
        "decision": decision.model_dump(),
        "messages": messages,
    }
