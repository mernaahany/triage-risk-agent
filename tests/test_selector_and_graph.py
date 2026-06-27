from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage

import app.agent.review_agent as review_agent_module
from app.core.selector import TestSelector
from app.core.service_mapper import ServiceMapper
from app.core.test_catalog import TestCatalog
from app.graph import _needs_review, graph
from app.models import ChangedFile, ServiceMatch


class DummyGitHub:
    def __init__(self, files: list[ChangedFile]) -> None:
        self.files = files
        self.comments: list[str] = []

    async def get_pull_request(self, owner: str, repo: str, number: int):  # noqa: ANN001
        return type(
            "PullRequest",
            (),
            {
                "title": "Change",
                "body": None,
                "base_sha": "base",
                "head_sha": "head",
            },
        )()

    async def get_pull_request_files(self, owner: str, repo: str, number: int):  # noqa: ANN001
        return self.files

    async def post_pr_comment(self, owner: str, repo: str, number: int, body: str):  # noqa: ANN001
        self.comments.append(body)
        return type("Comment", (), {"html_url": "https://example.com/comment"})()

    async def fetch_pr(self, owner: str, repo: str, number: int):  # noqa: ANN001
        return await self.get_pull_request(owner, repo, number)

    async def fetch_changed_files(self, owner: str, repo: str, number: int):  # noqa: ANN001
        return await self.get_pull_request_files(owner, repo, number)

    async def post_comment(self, owner: str, repo: str, number: int, body: str):  # noqa: ANN001
        return await self.post_pr_comment(owner, repo, number, body)


def _catalog() -> TestCatalog:
    catalog_file = Path(__file__).resolve().parents[1] / "configs" / "test_ownership.yaml"
    return TestCatalog(test_file=str(catalog_file))


def _mapper() -> ServiceMapper:
    mapping_file = Path(__file__).resolve().parents[1] / "configs" / "service_map.yaml"
    return ServiceMapper(mapping_file=str(mapping_file))


def test_selector_returns_smoke_tests_for_docs_only() -> None:
    catalog = _catalog()
    selector = TestSelector(catalog=catalog)

    selected = selector.select(
        risk_score=0,
        services=[ServiceMatch(service="docs")],
        files=[ChangedFile(filename="docs/guide.txt")],
    )

    assert selected.strategy == "docs_only"
    assert selected.tests == ["TAP-1", "TAP-2", "TAP-6"]


def test_selector_uses_fallback_for_unmapped_paths() -> None:
    catalog = _catalog()
    selector = TestSelector(catalog=catalog)

    selected = selector.select(
        risk_score=10,
        services=[ServiceMatch(service="unmapped")],
        files=[ChangedFile(filename="random/unknown.py")],
    )

    assert selected.strategy == "fallback"
    assert selected.tests == ["TAP-1", "TAP-2", "TAP-6", "TAP-20"]


def test_service_mapper_marks_ambiguous_docs_paths() -> None:
    mapper = _mapper()

    matches = mapper.map_files([ChangedFile(filename="README.md")])
    docs = next(match for match in matches if match.service == "docs")

    assert docs.ambiguous is True
    assert "README.md" in docs.matched_files


def test_needs_review_for_unmapped_files() -> None:
    assert _needs_review(
        [ServiceMatch(service="unmapped")],
        [ChangedFile(filename="src/unknown.py")],
        risk_score=12,
        risk_details={},
    )


def test_graph_skips_review_for_docs_only(monkeypatch) -> None:
    files = [ChangedFile(filename="docs/guide.txt", additions=2, deletions=1)]
    dummy = DummyGitHub(files)

    import app.graph as graph_module

    monkeypatch.setattr(graph_module, "github", dummy)
    monkeypatch.setattr(graph_module.settings, "slack_webhook_url", None)
    monkeypatch.setattr(graph_module.settings, "uipath_trigger_url", None)
    monkeypatch.setattr(graph_module.settings, "auto_execute", False)

    state = graph.invoke(
        {
            "source_payload": {
                "owner": "octo",
                "repo": "repo",
                "pr_number": 1,
            },
            "trigger_source": "manual",
        }
    )

    assert state["result"].selected_tests.strategy == "docs_only"
    assert state["result"].review_summary is None
    assert dummy.comments


def test_graph_triggers_review_for_unmapped_files(monkeypatch) -> None:
    files = [ChangedFile(filename="unknown/file.py", additions=3, deletions=1)]
    dummy = DummyGitHub(files)

    async def fake_review(prompt: str):  # noqa: ANN001
        return {"summary": "Manual review", "messages": []}

    import app.graph as graph_module

    monkeypatch.setattr(graph_module, "github", dummy)
    monkeypatch.setattr(graph_module, "explain_triage_context", fake_review)
    monkeypatch.setattr(graph_module.settings, "slack_webhook_url", None)
    monkeypatch.setattr(graph_module.settings, "uipath_trigger_url", None)
    monkeypatch.setattr(graph_module.settings, "auto_execute", False)

    state = graph.invoke(
        {
            "source_payload": {
                "owner": "octo",
                "repo": "repo",
                "pr_number": 2,
            },
            "trigger_source": "manual",
        }
    )

    assert state["result"].review_summary == "Manual review"
    assert state["result"].impacted_services[0].service == "unmapped"


def test_review_agent_fails_cleanly_on_invalid_json(monkeypatch) -> None:
    class FakeGraph:
        async def ainvoke(self, state):  # noqa: ANN001
            return {"messages": [AIMessage(content="not json")]}

    monkeypatch.setattr(review_agent_module, "REVIEW_GRAPH", FakeGraph())

    result = review_agent_module.REVIEW_GRAPH
    assert result is not None

    import asyncio

    review = asyncio.run(review_agent_module.explain_triage_context("check"))

    assert review["summary"].startswith("LLM review failed: invalid decision schema")
    assert review["decision"]["action"] == "none"


def test_review_agent_repairs_invalid_json_once(monkeypatch) -> None:
    class FakeGraph:
        def __init__(self) -> None:
            self.calls = 0

        async def ainvoke(self, state):  # noqa: ANN001
            self.calls += 1
            if self.calls == 1:
                return {"messages": [AIMessage(content="not json")]}
            return {
                "messages": [
                    AIMessage(
                        content=(
                            '{"ambiguous": false, "reason": "clear mapping", "action": "none"}'
                        )
                    )
                ]
            }

    fake_graph = FakeGraph()
    monkeypatch.setattr(review_agent_module, "REVIEW_GRAPH", fake_graph)

    import asyncio

    review = asyncio.run(review_agent_module.explain_triage_context("check"))

    assert fake_graph.calls == 2
    assert review["summary"] == "Not ambiguous: clear mapping (action=none)"
    assert review["decision"]["action"] == "none"
