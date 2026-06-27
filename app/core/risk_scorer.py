from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.models import ChangedFile, RiskBand, RiskBreakdown, ServiceMatch
from app.utils.json_loader import load_json, load_yaml


@dataclass
class RiskScorer:
    """Deterministic risk scorer for PR changes.

    Uses service weights, criticality, change size, and flaky test history
    to produce a deterministic risk score (0-100) and classification.

    Reads configs/risk_rules.yaml and configs/flaky_history.json
    """

    rules_file: str = "configs/risk_rules.yaml"
    flaky_file: str = "configs/flaky_history.json"

    def __post_init__(self) -> None:
        """Load risk scoring rules and flaky test history."""
        raw = load_yaml(self._resolve_path(self.rules_file)) or {}
        self.service_weights: dict[str, int] = raw.get("service_weights", {})
        self.criticality_weights: dict[str, int] = raw.get("criticality_weights", {})
        self.change_size: dict[str, int] = raw.get("change_size", {})
        self.flaky_penalty_default: int = raw.get("flaky_penalty", {}).get("default", 8)
        self.docs_only_bonus: int = int(raw.get("docs_only_bonus", 25))
        self.config_change_bonus: int = int(raw.get("config_change_bonus", 8))
        self.ci_change_bonus: int = int(raw.get("ci_change_bonus", 12))
        self.large_pr_bonus: int = int(raw.get("large_pr_bonus", 10))
        self.large_pr_file_threshold: int = int(
            raw.get("large_pr_thresholds", {}).get("files", 15)
        )
        self.large_pr_line_threshold: int = int(
            raw.get("large_pr_thresholds", {}).get("lines", 300)
        )
        self.thresholds: dict[str, int] = raw.get("thresholds", {})

        self.flaky_history: dict[str, float] = (
            load_json(self._resolve_path(self.flaky_file))
            if self._exists(self._resolve_path(self.flaky_file))
            else {}
        )

    def score(
        self,
        services: list[ServiceMatch],
        files: list[ChangedFile],
        candidate_tests: list[str],
    ) -> tuple[int, list[RiskBreakdown], dict[str, object]]:
        """Score PR risk deterministically.

        Risk is based on:
        - Service base weight and criticality
        - Number of files changed (per-file penalty)
        - Number of lines changed (per-50-lines penalty)
        - Flaky test history for candidate tests

        Args:
            services: Impacted services with criticality.
            files: Changed files with line counts.
            candidate_tests: Tests that could run (for flaky penalty).

        Returns:
            Tuple of (overall_score: 0-100, per-service_breakdowns).
        """
        breakdowns: list[RiskBreakdown] = []
        file_count = len(files)
        changed_lines = sum((f.additions + f.deletions) for f in files)
        line_units = 0 if changed_lines == 0 else max(1, changed_lines // 50)
        per_file = int(self.change_size.get("per_file", 2))
        per_line_unit = int(self.change_size.get("per_50_lines", 3))
        flaky_penalty = self._flaky_penalty_for_tests(candidate_tests)

        docs_only = self._is_docs_only(files)
        config_changes = self._has_path_prefix(files, ("configs/", "config/", "requirements"))
        ci_changes = self._has_path_prefix(files, (".github/", "ci/", ".github/workflows/"))
        large_pr = file_count >= self.large_pr_file_threshold or changed_lines >= self.large_pr_line_threshold

        service_scores: list[int] = []
        for svc in services:
            service_base = int(
                self.service_weights.get(svc.service, settings.github_default_service_weight)
            )
            criticality = int(self.criticality_weights.get(svc.criticality.value, 0))
            service_bonus = self._service_bonus(svc.service, config_changes, ci_changes)
            service_score = service_base + criticality + service_bonus
            service_scores.append(service_score)

            breakdowns.append(
                RiskBreakdown(
                    service=svc.service,
                    score=min(100, max(0, service_score)),
                    reason=self._reason(
                        svc.service,
                        service_base,
                        criticality,
                        service_bonus,
                        file_count,
                        changed_lines,
                        flaky_penalty,
                        docs_only,
                        config_changes,
                        ci_changes,
                        large_pr,
                    ),
                    criticality=svc.criticality,
                )
            )

        service_component = sum(service_scores)
        change_component = file_count * per_file + line_units * per_line_unit
        global_component = flaky_penalty
        if docs_only:
            global_component -= self.docs_only_bonus
        if config_changes:
            global_component += self.config_change_bonus
        if ci_changes:
            global_component += self.ci_change_bonus
        if large_pr:
            global_component += self.large_pr_bonus

        total = self._clamp(service_component + change_component + global_component)
        details: dict[str, object] = {
            "service_component": service_component,
            "change_component": change_component,
            "global_component": global_component,
            "file_count": file_count,
            "changed_lines": changed_lines,
            "docs_only": docs_only,
            "config_changes": config_changes,
            "ci_changes": ci_changes,
            "large_pr": large_pr,
            "flaky_penalty": flaky_penalty,
            "service_scores": {
                breakdown.service: breakdown.score for breakdown in breakdowns
            },
        }

        return total, breakdowns, details

    def classify(self, score: int) -> str:
        """Classify risk score into a band (high/medium/low).

        Args:
            score: Risk score (0-100).

        Returns:
            Risk band string ('high', 'medium', or 'low').
        """
        if score >= int(self.thresholds.get("high", 85)):
            return "high"
        if score >= int(self.thresholds.get("medium", 65)):
            return "medium"
        return "low"

    def get_risk_band(self, score: int) -> RiskBand:
        """Get RiskBand enum for a score.

        Args:
            score: Risk score (0-100).

        Returns:
            RiskBand enum value.
        """
        band_str = self.classify(score)
        return RiskBand(band_str)

    def _flaky_penalty_for_tests(self, tests: list[str]) -> int:
        """Calculate flakiness penalty based on candidate test history.

        If max flakiness >= 10%, add flaky_penalty + 4.
        If max flakiness >= 5%, add flaky_penalty.
        Otherwise add 0.

        Args:
            tests: Candidate test IDs.

        Returns:
            Penalty score (0-12+).
        """
        if not tests:
            return 0

        max_flaky = max((self.flaky_history.get(t, 0.0) for t in tests), default=0.0)
        if max_flaky >= 0.1:
            return self.flaky_penalty_default + 4
        if max_flaky >= 0.05:
            return self.flaky_penalty_default
        return 0

    def _service_bonus(
        self, service: str, config_changes: bool, ci_changes: bool
    ) -> int:
        bonus = 0
        if service in {"configs", "requirements"} and config_changes:
            bonus += self.config_change_bonus
        if service in {"ci"} and ci_changes:
            bonus += self.ci_change_bonus
        return bonus

    @staticmethod
    def _reason(
        service: str,
        service_base: int,
        criticality: int,
        service_bonus: int,
        file_count: int,
        changed_lines: int,
        flaky_penalty: int,
        docs_only: bool,
        config_changes: bool,
        ci_changes: bool,
        large_pr: bool,
    ) -> str:
        """Build human-readable reason for risk score.

        Args:
            service: Service name.
            file_count: Number of files changed.
            changed_lines: Total lines added/deleted.
            flaky_penalty: Flakiness penalty applied.

        Returns:
            Human-readable reason string.
        """
        parts = [
            f"{service} impacted",
            f"base={service_base}",
            f"criticality={criticality}",
            f"service_bonus={service_bonus}",
            f"{file_count} files changed",
            f"{changed_lines} lines touched",
        ]
        if flaky_penalty:
            parts.append(f"flaky_penalty={flaky_penalty}")
        if docs_only:
            parts.append("docs_only")
        if config_changes:
            parts.append("config_changes")
        if ci_changes:
            parts.append("ci_changes")
        if large_pr:
            parts.append("large_pr")
        return "; ".join(parts)

    @staticmethod
    def _clamp(value: int) -> int:
        return max(0, min(100, int(value)))

    @staticmethod
    def _has_path_prefix(files: list[ChangedFile], prefixes: tuple[str, ...]) -> bool:
        for file in files:
            filename = file.filename.replace("\\", "/")
            if any(filename.startswith(prefix) for prefix in prefixes):
                return True
        return False

    @staticmethod
    def _is_docs_only(files: list[ChangedFile]) -> bool:
        from app.utils.path_utils import is_docs_only

        return is_docs_only([file.filename for file in files])

    @staticmethod
    def _exists(path: str) -> bool:
        """Check if file exists.

        Args:
            path: File path.

        Returns:
            True if file exists and is readable.
        """
        try:
            with open(path, "r", encoding="utf-8"):
                return True
        except Exception:
            return False

    @staticmethod
    def _resolve_path(path: str) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            return str(candidate)
        return str(Path(__file__).resolve().parents[2] / candidate)
