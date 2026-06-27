from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings
from app.models import ChangedFile, GitHubComment, GitHubPullRequest, GitHubWorkflowDispatchResult

logger = logging.getLogger(__name__)


class GitHubAPIError(RuntimeError):
    """Raised when the GitHub API returns an error or cannot be reached."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str | None = None,
        method: str | None = None,
        retriable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.url = url
        self.method = method
        self.retriable = retriable

    @property
    def category(self) -> str:
        if self.status_code is None:
            return "network"
        if self.status_code == 401:
            return "unauthorized"
        if self.status_code == 403:
            return "forbidden"
        if self.status_code == 404:
            return "not_found"
        if self.status_code == 429:
            return "rate_limited"
        if 500 <= self.status_code < 600:
            return "server_error"
        return "http_error"


@dataclass
class GitHubClient:
    """GitHub API client for reading PR metadata and posting comments."""

    token: str | None = settings.github_token
    api_version: str = settings.github_api_version
    base_url: str = "https://api.github.com"
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_factor: float = 0.5
    transport: httpx.AsyncBaseTransport | None = None

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": self.api_version,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.timeout_seconds,
            read=self.timeout_seconds,
            write=self.timeout_seconds,
            pool=self.timeout_seconds,
        )

    @staticmethod
    def _payload_size(kwargs: dict[str, Any]) -> int:
        payload = kwargs.get("json")
        if payload is None:
            payload = kwargs.get("data")
        if payload is None:
            return 0
        try:
            return len(json.dumps(payload, default=str, ensure_ascii=True).encode("utf-8"))
        except Exception:
            return 0

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        last_error: GitHubAPIError | None = None
        payload_size = self._payload_size(kwargs)

        for attempt in range(self.max_retries + 1):
            started = time.perf_counter()
            logger.info(
                "github request method=%s url=%s payload_bytes=%s attempt=%s",
                method,
                url,
                payload_size,
                attempt + 1,
            )
            try:
                response = await client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError) as exc:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                logger.warning(
                    "github request failed method=%s url=%s elapsed_ms=%.2f error=%s",
                    method,
                    url,
                    elapsed_ms,
                    exc,
                )
                retriable = attempt < self.max_retries
                last_error = GitHubAPIError(
                    f"GitHub request failed: {exc}",
                    url=url,
                    method=method,
                    retriable=retriable,
                )
                if not retriable:
                    raise last_error from exc
                await asyncio.sleep(self._backoff(attempt))
                continue

            if response.status_code < 400:
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                logger.info(
                    "github response method=%s url=%s status=%s elapsed_ms=%.2f",
                    method,
                    url,
                    response.status_code,
                    elapsed_ms,
                )
                return response

            error = self._error_from_response(response, method=method, url=url)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            logger.warning(
                "github response error method=%s url=%s status=%s elapsed_ms=%.2f error=%s",
                method,
                url,
                response.status_code,
                elapsed_ms,
                error,
            )
            if error.retriable and attempt < self.max_retries:
                await asyncio.sleep(self._backoff(attempt, response=response))
                last_error = error
                continue

            raise error

        if last_error is not None:
            raise last_error
        raise GitHubAPIError("GitHub request failed without a response", url=url, method=method)

    async def check_connection(self, owner: str | None = None, repo: str | None = None) -> dict[str, Any]:
        owner = owner or settings.github_owner
        repo = repo or settings.github_repo
        configured = bool(self.token and owner and repo)
        if not configured:
            return {
                "enabled": bool(self.token),
                "configured": False,
                "reachable": False,
                "last_status": "missing GitHub token or repository coordinates",
                "last_error": None,
            }

        url = f"{self.base_url}/repos/{owner}/{repo}"
        started = time.perf_counter()
        logger.info("github check url=%s", url)
        try:
            async with httpx.AsyncClient(timeout=self._timeout(), transport=self.transport) as client:
                response = await client.get(url, headers=self._headers())
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            logger.info(
                "github check response url=%s status=%s elapsed_ms=%.2f",
                url,
                response.status_code,
                elapsed_ms,
            )
            if response.status_code < 400:
                return {
                    "enabled": True,
                    "configured": True,
                    "reachable": True,
                    "last_status": f"reachable ({response.status_code})",
                    "last_error": None,
                }
            error = self._error_from_response(response, method="GET", url=url)
            return {
                "enabled": True,
                "configured": True,
                "reachable": False,
                "last_status": f"unreachable ({response.status_code})",
                "last_error": str(error),
            }
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            logger.warning(
                "github check failed url=%s elapsed_ms=%.2f error=%s",
                url,
                elapsed_ms,
                exc,
            )
            return {
                "enabled": True,
                "configured": True,
                "reachable": False,
                "last_status": "unreachable",
                "last_error": str(exc),
            }


    def _backoff(
        self, attempt: int, *, response: httpx.Response | None = None
    ) -> float:
        retry_after = self._retry_after_seconds(response) if response else None
        if retry_after is not None:
            return retry_after
        return min(self.backoff_factor * (2**attempt), 8.0)

    @staticmethod
    def _retry_after_seconds(response: httpx.Response | None) -> float | None:
        if response is None:
            return None
        retry_after = response.headers.get("Retry-After")
        if not retry_after:
            return None
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            return None

    @staticmethod
    def _error_from_response(
        response: httpx.Response, *, method: str, url: str
    ) -> GitHubAPIError:
        message = GitHubClient._response_message(response)
        status_code = response.status_code
        retriable = status_code == 429 or 500 <= status_code < 600
        if status_code == 403 and "rate limit" in message.lower():
            retriable = True
        return GitHubAPIError(
            f"GitHub API error {status_code}: {message}",
            status_code=status_code,
            url=url,
            method=method,
            retriable=retriable,
        )

    @staticmethod
    def _response_message(response: httpx.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = payload.get("message")
                if message:
                    return str(message)
        except Exception:
            pass
        text = response.text.strip()
        return text[:300] if text else response.reason_phrase

    async def get_pull_request(
        self, owner: str, repo: str, number: int
    ) -> GitHubPullRequest:
        """Fetch PR metadata from GitHub."""
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{number}"
        async with httpx.AsyncClient(
            timeout=self._timeout(), transport=self.transport
        ) as client:
            response = await self._request(client, "GET", url, headers=self._headers())
            payload = response.json()

        base = payload.get("base") or {}
        head = payload.get("head") or {}

        return GitHubPullRequest(
            number=int(payload.get("number", number)),
            title=payload.get("title"),
            body=payload.get("body"),
            state=payload.get("state"),
            draft=bool(payload.get("draft", False)),
            merged=bool(payload.get("merged", False)),
            base_sha=base.get("sha"),
            head_sha=head.get("sha"),
            base_ref=base.get("ref"),
            head_ref=head.get("ref"),
            changed_files=payload.get("changed_files"),
            additions=payload.get("additions"),
            deletions=payload.get("deletions"),
            html_url=payload.get("html_url"),
            url=payload.get("url"),
            commits=payload.get("commits"),
            mergeable=payload.get("mergeable"),
            merged_at=payload.get("merged_at"),
        )

    async def fetch_pr(self, owner: str, repo: str, number: int) -> GitHubPullRequest:
        """Compatibility wrapper used by the triage graph."""
        return await self.get_pull_request(owner, repo, number)

    async def get_pull_request_files(
        self, owner: str, repo: str, number: int
    ) -> list[ChangedFile]:
        """Fetch all changed files for a PR, following pagination as needed."""
        files: list[ChangedFile] = []
        page = 1
        per_page = 100
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{number}/files"

        async with httpx.AsyncClient(
            timeout=self._timeout(), transport=self.transport
        ) as client:
            while True:
                response = await self._request(
                    client,
                    "GET",
                    url,
                    headers=self._headers(),
                    params={"per_page": per_page, "page": page},
                )
                payload = response.json()
                if not isinstance(payload, list):
                    raise GitHubAPIError(
                        "GitHub files response was not a list",
                        status_code=response.status_code,
                        url=url,
                        method="GET",
                    )

                for item in payload:
                    files.append(self._parse_file(item))

                if len(payload) < per_page:
                    break
                page += 1

        return files

    async def fetch_changed_files(
        self, owner: str, repo: str, number: int
    ) -> list[ChangedFile]:
        """Compatibility wrapper used by the triage graph."""
        return await self.get_pull_request_files(owner, repo, number)

    async def post_pr_comment(
        self, owner: str, repo: str, number: int, body: str
    ) -> GitHubComment:
        """Post a comment on a PR."""
        url = f"{self.base_url}/repos/{owner}/{repo}/issues/{number}/comments"
        async with httpx.AsyncClient(
            timeout=self._timeout(), transport=self.transport
        ) as client:
            response = await self._request(
                client,
                "POST",
                url,
                headers=self._headers(),
                json={"body": body},
            )
            payload = response.json()

        return GitHubComment(
            id=payload.get("id"),
            body=str(payload.get("body", body)),
            html_url=payload.get("html_url"),
            url=payload.get("url"),
            created_at=payload.get("created_at"),
        )

    async def post_comment(
        self, owner: str, repo: str, number: int, body: str
    ) -> GitHubComment:
        """Compatibility wrapper used by the triage graph."""
        return await self.post_pr_comment(owner, repo, number, body)

    async def dispatch_workflow(
        self,
        owner: str,
        repo: str,
        workflow_id: str,
        ref: str,
        inputs: dict[str, Any] | None = None,
    ) -> GitHubWorkflowDispatchResult:
        """Dispatch a GitHub Actions workflow."""
        url = f"{self.base_url}/repos/{owner}/{repo}/actions/workflows/{workflow_id}/dispatches"
        payload: dict[str, Any] = {"ref": ref}
        if inputs:
            payload["inputs"] = inputs

        async with httpx.AsyncClient(
            timeout=self._timeout(), transport=self.transport
        ) as client:
            response = await self._request(
                client,
                "POST",
                url,
                headers=self._headers(),
                json=payload,
            )

        return GitHubWorkflowDispatchResult(
            workflow_id=str(workflow_id),
            ref=ref,
            dispatched=True,
            status_code=response.status_code,
            message="Workflow dispatch accepted",
        )

    async def trigger_workflow(
        self,
        owner: str,
        repo: str,
        workflow_id: str,
        ref: str,
        inputs: dict[str, Any] | None = None,
    ) -> GitHubWorkflowDispatchResult:
        """Compatibility wrapper used by the triage graph."""
        return await self.dispatch_workflow(owner, repo, workflow_id, ref, inputs)

    @staticmethod
    def _parse_file(item: dict[str, Any]) -> ChangedFile:
        status = str(item.get("status", "modified"))
        previous_filename = item.get("previous_filename")
        patch = item.get("patch")
        additions = int(item.get("additions", 0) or 0)
        deletions = int(item.get("deletions", 0) or 0)
        changes = int(item.get("changes", additions + deletions) or 0)
        is_binary = bool(
            patch is None
            and changes > 0
            and additions == 0
            and deletions == 0
        )

        return ChangedFile(
            filename=str(item.get("filename", "")),
            previous_filename=previous_filename,
            status=status,
            additions=additions,
            deletions=deletions,
            changes=changes,
            patch=patch,
            is_binary=is_binary,
            sha=item.get("sha"),
            blob_url=item.get("blob_url"),
            raw_url=item.get("raw_url"),
            contents_url=item.get("contents_url"),
        )


async def check_github_connection(
    owner: str | None = None,
    repo: str | None = None,
    client: GitHubClient | None = None,
) -> dict[str, Any]:
    github_client = client or GitHubClient()
    return await github_client.check_connection(owner=owner, repo=repo)
