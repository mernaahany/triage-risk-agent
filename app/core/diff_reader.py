from __future__ import annotations

from app.integrations.github_client import GitHubClient
from app.models import ChangedFile


class DiffReader:
    def __init__(self, github: GitHubClient):
        self.github = github

    async def read_changed_files(
        self,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> list[ChangedFile]:
        return await self.github.get_pull_request_files(owner, repo, pr_number)
