from __future__ import annotations

import asyncio

import app.api.diagnostics as diagnostics_module


def test_graph_diagnostics_reports_core_topology() -> None:
    status = diagnostics_module._graph_diagnostics()

    assert "fetch_pr_context" in status["nodes"]
    assert "summarize_result" in status["nodes"]
    assert status["health"]["compiled"] is True
    assert status["health"]["has_review_node"] is True
    assert "choose_tests" in status["conditional_branches"]


def test_verify_system_runs_checks_in_order(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_github_connection():  # noqa: ANN001
        calls.append("github")
        return {"reachable": True}

    async def fake_llm_diagnostics(prompt=None):  # noqa: ANN001
        calls.append("llm")
        return {"status": {"enabled": True}}

    async def fake_slack_connection():  # noqa: ANN001
        calls.append("slack")
        return {"reachable": True}

    async def fake_uipath_connection():  # noqa: ANN001
        calls.append("uipath")
        return {"reachable": True}

    monkeypatch.setattr(diagnostics_module, "check_github_connection", fake_github_connection)
    monkeypatch.setattr(diagnostics_module, "_llm_diagnostics", fake_llm_diagnostics)
    monkeypatch.setattr(diagnostics_module, "check_slack_connection", fake_slack_connection)
    monkeypatch.setattr(diagnostics_module, "check_uipath_connection", fake_uipath_connection)

    report = asyncio.run(diagnostics_module.verify_system())

    assert calls == ["github", "llm", "slack", "uipath"]
    assert report["github"]["reachable"] is True
    assert report["llm"]["status"]["enabled"] is True
