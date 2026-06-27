from __future__ import annotations

from enum import Enum
from typing import Any, TypedDict

from pydantic import BaseModel, ConfigDict, Field


class Criticality(str, Enum):
    """Service criticality level."""

    high = "high"
    medium = "medium"
    low = "low"


class RiskBand(str, Enum):
    """Risk classification band."""

    high = "high"
    medium = "medium"
    low = "low"


class ChangedFile(BaseModel):
    """Represents a file changed in a PR."""

    filename: str
    """File path (relative to repo root)."""
    previous_filename: str | None = None
    """Original path for renamed files, if available."""
    status: str = "modified"
    """Git status: added, modified, removed, renamed, etc."""
    additions: int = 0
    """Number of lines added."""
    deletions: int = 0
    """Number of lines deleted."""
    changes: int = 0
    """Total changes (additions + deletions)."""
    patch: str | None = None
    """Optional diff patch content."""
    is_binary: bool = False
    """Whether GitHub marked the file as binary or omitted a patch."""
    sha: str | None = None
    """Blob SHA for the file, when available."""
    blob_url: str | None = None
    """Blob URL for the file, when available."""
    raw_url: str | None = None
    """Raw content URL for the file, when available."""
    contents_url: str | None = None
    """Repository contents API URL for the file, when available."""

    def candidate_paths(self) -> list[str]:
        """Return paths that should be considered for mapping and docs detection."""
        paths = [self.filename]
        if self.previous_filename and self.previous_filename != self.filename:
            paths.append(self.previous_filename)
        return paths


class PRContext(BaseModel):
    """GitHub PR context and metadata."""

    owner: str
    """GitHub repository owner/organization."""
    repo: str
    """GitHub repository name."""
    number: int
    """PR number."""
    title: str | None = None
    """PR title."""
    body: str | None = None
    """PR description."""
    base_sha: str | None = None
    """Base commit SHA."""
    head_sha: str | None = None
    """Head commit SHA."""
    source_payload: dict[str, Any] = Field(default_factory=dict)
    """Raw webhook or manual trigger payload."""
    changed_files: list[ChangedFile] = Field(default_factory=list)
    """List of files changed in this PR."""


class ServiceMatch(BaseModel):
    """A service impacted by PR changes."""

    service: str
    """Service name (e.g., 'payment', 'auth', 'unmapped')."""
    owner: str | None = None
    """Owning team or person for the impacted service."""
    criticality: Criticality = Criticality.medium
    """Service criticality level."""
    matched_files: list[str] = Field(default_factory=list)
    """Files matched to this service."""
    matched_patterns: list[str] = Field(default_factory=list)
    """Patterns that matched files for this service."""
    ambiguous: bool = False
    """Whether more than one mapping rule matched and the service choice is uncertain."""


class TestCaseMeta(BaseModel):
    """Metadata for a test case from the catalog."""

    __test__ = False

    test_id: str
    """Unique test identifier (e.g., 'TAP-2')."""
    name: str | None = None
    """Human-readable test name."""
    service: str
    """Service this test covers."""
    is_smoke: bool = False
    """Whether this is a smoke test."""
    is_fallback: bool = False
    """Whether this is a fallback test."""
    requirement_key: str | None = None
    """Optional requirement being tested."""
    priority: str | None = None
    """Test priority from the catalog."""
    automation_type: str | None = None
    """Manual/automated/etc."""
    duration: int | float | None = None
    """Estimated duration in minutes."""
    tags: list[str] = Field(default_factory=list)
    """Free-form catalog tags."""
    owner: str | None = None
    """Test owner."""
    criticality: str | None = None
    """Catalog criticality value."""
    model_config = ConfigDict(extra="allow")

    @property
    def id(self) -> str:
        """Compatibility alias for catalog exports that use `id`."""
        return self.test_id


class GitHubPullRequest(BaseModel):
    """Typed metadata for a GitHub pull request."""

    number: int
    title: str | None = None
    body: str | None = None
    state: str | None = None
    draft: bool = False
    merged: bool = False
    base_sha: str | None = None
    head_sha: str | None = None
    base_ref: str | None = None
    head_ref: str | None = None
    changed_files: int | None = None
    additions: int | None = None
    deletions: int | None = None
    html_url: str | None = None
    url: str | None = None
    commits: int | None = None
    mergeable: bool | None = None
    merged_at: str | None = None


class GitHubComment(BaseModel):
    """Typed representation of a PR comment response."""

    id: int | None = None
    body: str
    html_url: str | None = None
    url: str | None = None
    created_at: str | None = None


class GitHubWorkflowDispatchResult(BaseModel):
    """Typed representation of a workflow dispatch request."""

    workflow_id: str
    ref: str
    dispatched: bool = True
    status_code: int = 204
    message: str | None = None


class RiskBreakdown(BaseModel):
    """Risk score breakdown per service."""

    service: str
    """Service name."""
    score: int
    """Risk score (0–100) for this service."""
    reason: str
    """Human-readable reason for the score."""
    criticality: Criticality = Criticality.medium
    """Service criticality."""


class SelectedTests(BaseModel):
    """Selected tests for execution."""

    tests: list[str] = Field(default_factory=list)
    """List of selected test IDs."""
    strategy: str
    """Selection strategy (e.g., 'minimal', 'high_risk', 'fallback')."""
    reason: str
    """Human-readable reason for selection."""


class TriageResult(BaseModel):
    """Final triage result."""

    pr_number: int
    """PR number."""
    repo: str
    """Repository identifier."""
    impacted_services: list[ServiceMatch]
    """Services impacted by the PR."""
    risk_score: int
    """Overall risk score (0–100)."""
    risk_band: RiskBand
    """Risk classification band."""
    risk_breakdown: list[RiskBreakdown]
    """Per-service risk breakdown."""
    selected_tests: SelectedTests
    """Selected tests for this PR."""
    decision: str
    """Final decision (high/medium/low)."""
    evidence: dict[str, Any] = Field(default_factory=dict)
    """Evidence payload (files changed, impacted services, etc.)."""
    review_summary: str | None = None
    """Optional LLM review summary for ambiguous cases."""
    review_result: dict[str, Any] | None = None
    """Optional structured LLM review payload."""
    github_comment_url: str | None = None
    """URL of the posted GitHub comment, if any."""
    slack_notification_sent: bool = False
    """Whether a Slack notification was attempted and sent."""
    uipath_triggered: bool = False
    """Whether the UiPath trigger was called."""
    summary: str
    """Human-readable summary."""


class TriageState(TypedDict, total=False):
    """LangGraph state for PR triage workflow."""

    pr_context: PRContext
    """GitHub PR context."""
    event_name: str
    """Incoming event name (pull_request, manual, etc.)."""
    trigger_source: str
    """Origin of the request (github_webhook, manual, api, etc.)."""
    source_payload: dict[str, Any]
    """Raw inbound payload from the API layer."""
    skip_pipeline: bool
    """True when the graph should short-circuit to summarization."""
    warnings: list[str]
    """Non-fatal warnings collected during triage."""
    service_matches: list[ServiceMatch]
    """Matched services."""
    risk_breakdown: list[RiskBreakdown]
    """Risk breakdown per service."""
    risk_details: dict[str, Any]
    """Detailed scoring components for debugging and auditability."""
    selected_tests: SelectedTests
    """Selected tests."""
    risk_score: int
    """Overall risk score."""
    risk_band: RiskBand
    """Risk band classification."""
    decision: str
    """Final decision."""
    evidence: dict[str, Any]
    """Evidence payload."""
    review_summary: str
    """Optional review summary from the LLM review agent."""
    review_result: dict[str, Any]
    """Structured review payload from the LLM review agent."""
    review_messages: list[dict[str, Any]]
    """Review agent messages for diagnostics."""
    needs_review: bool
    """Whether the review agent should be consulted."""
    comment_body: str
    """Rendered GitHub PR comment body."""
    slack_payload: dict[str, Any]
    """Slack payload to send if configured."""
    uipath_payload: dict[str, Any]
    """Payload sent to UiPath."""
    github_comment_url: str
    """GitHub comment URL returned after posting."""
    slack_notification_sent: bool
    """True when Slack notification was sent."""
    uipath_triggered: bool
    """True when UiPath submission was sent."""
    result: TriageResult
    """Final triage result."""
    error: str | None
    """Error message if workflow failed."""
