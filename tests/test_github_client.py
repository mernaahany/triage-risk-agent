from __future__ import annotations

import asyncio
from urllib.parse import parse_qs

import httpx

from app.integrations.github_client import GitHubAPIError, GitHubClient


def test_github_client_paginates_and_parses_changed_files() -> None:
    calls: list[tuple[str, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.url.query.decode())
        calls.append((request.url.path, query))

        if request.url.path.endswith("/pulls/12/files"):
            page = int(query.get("page", ["1"])[0])
            if page == 1:
                items = [
                    {
                        "filename": f"backend/auth/file_{index}.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "changes": 2,
                        "patch": "@@",
                    }
                    for index in range(100)
                ]
                return httpx.Response(200, json=items)

            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "docs/guide.md",
                        "previous_filename": "README.md",
                        "status": "renamed",
                        "additions": 0,
                        "deletions": 0,
                        "changes": 1,
                        "patch": None,
                    },
                    {
                        "filename": "assets/logo.bin",
                        "status": "modified",
                        "additions": 0,
                        "deletions": 0,
                        "changes": 1,
                        "patch": None,
                    },
                ],
            )

        if request.url.path.endswith("/pulls/12"):
            return httpx.Response(
                200,
                json={
                    "number": 12,
                    "title": "Improve auth flow",
                    "body": "details",
                    "state": "open",
                    "base": {"sha": "base-sha", "ref": "main"},
                    "head": {"sha": "head-sha", "ref": "feature"},
                    "changed_files": 102,
                    "additions": 10,
                    "deletions": 2,
                },
            )

        if request.url.path.endswith("/comments"):
            return httpx.Response(
                201,
                json={
                    "id": 99,
                    "body": request.content.decode(),
                    "html_url": "https://example.com/comment/99",
                },
            )

        return httpx.Response(404, json={"message": "not found"})

    client = GitHubClient(transport=httpx.MockTransport(handler), max_retries=0)

    pr = asyncio.run(client.get_pull_request("octo", "repo", 12))
    assert pr.number == 12
    assert pr.base_sha == "base-sha"
    assert pr.head_sha == "head-sha"

    files = asyncio.run(client.get_pull_request_files("octo", "repo", 12))
    assert len(files) == 102
    assert files[100].previous_filename == "README.md"
    assert files[100].status == "renamed"
    assert files[101].is_binary is True

    comment = asyncio.run(
        client.post_pr_comment("octo", "repo", 12, "triage complete")
    )
    assert comment.id == 99

    assert calls[0][0].endswith("/pulls/12")
    assert calls[1][1]["page"] == ["1"]
    assert calls[2][1]["page"] == ["2"]


def test_github_client_distinguishes_http_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "PR not found"})

    client = GitHubClient(transport=httpx.MockTransport(handler), max_retries=0)

    try:
        asyncio.run(client.get_pull_request("octo", "repo", 404))
    except GitHubAPIError as exc:
        assert exc.status_code == 404
        assert exc.category == "not_found"
    else:
        raise AssertionError("Expected GitHubAPIError")
