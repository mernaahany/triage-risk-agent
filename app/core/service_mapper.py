from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from app.models import ChangedFile, Criticality, ServiceMatch
from app.utils.json_loader import load_yaml


@dataclass
class ServiceMapper:
    """Maps changed file paths to impacted services.

    Reads configs/service_map.yaml and matches file patterns to services.
    The longest matching rule wins, and ambiguous matches are flagged instead
    of being silently collapsed.

    Schema:
        mappings:
          - pattern: "backend/payment/**"
            service: "payment"
            criticality: "high"
    """

    mapping_file: str = "configs/service_map.yaml"

    def __post_init__(self) -> None:
        """Load service mapping configuration."""
        raw = load_yaml(self._resolve_path(self.mapping_file)) or {}
        self.mappings = self._load_rules(raw)
        self.mappings.sort(
            key=lambda rule: len(str(rule.get("pattern", ""))), reverse=True
        )

    def map_files(self, files: list[ChangedFile]) -> list[ServiceMatch]:
        """Map changed files to impacted services.

        Args:
            files: List of changed files.

        Returns:
            List of impacted services with their matched files.
            Files with no mapping are grouped under an 'unmapped' service.
        """
        bucket: dict[str, ServiceMatch] = {}

        for changed_file in files:
            matches = self._matches_for_file(changed_file)

            if not matches:
                self._add_bucket_file(
                    bucket,
                    "unmapped",
                    Criticality.low,
                    changed_file.filename,
                    owner=None,
                    matched_patterns=[],
                )
                continue

            winner = matches[0]
            service = str(winner["service"])
            criticality = self._criticality(winner.get("criticality"))
            owner = self._string_or_none(winner.get("owner"))
            ambiguous = len(matches) > 1 or len({m["service"] for m in matches}) > 1

            entry = self._add_bucket_file(
                bucket,
                service,
                criticality,
                changed_file.filename,
                owner=owner,
                ambiguous=ambiguous,
                matched_patterns=[str(match["pattern"]) for match in matches],
            )
            if changed_file.previous_filename and (
                changed_file.previous_filename != changed_file.filename
            ):
                entry.matched_files.append(changed_file.previous_filename)

        return list(bucket.values())

    def _matches_for_file(self, file: ChangedFile) -> list[dict[str, str]]:
        """Return all mapping rules that match a file or any renamed path."""
        candidate_paths = file.candidate_paths()
        matches: list[dict[str, str]] = []

        for rule in self.mappings:
            pattern = str(rule.get("pattern", "")).replace("\\", "/")
            if any(
                fnmatch(path.replace("\\", "/"), pattern) for path in candidate_paths
            ):
                matches.append(rule)

        return matches

    @staticmethod
    def _criticality(value: str | None) -> Criticality:
        try:
            return Criticality(value or "medium")
        except ValueError:
            return Criticality.medium

    def _load_rules(self, raw: dict) -> list[dict[str, str]]:
        """Load rules from both legacy and production service map schemas."""
        rules: list[dict[str, str]] = []

        services = raw.get("services")
        if isinstance(services, list):
            for service in services:
                if not isinstance(service, dict):
                    continue
                name = self._string_or_none(service.get("name"))
                if not name:
                    continue
                criticality = self._string_or_none(service.get("criticality")) or "medium"
                owner = self._string_or_none(service.get("owner"))
                patterns = service.get("patterns", [])
                if isinstance(patterns, str):
                    patterns = [patterns]
                if not isinstance(patterns, list):
                    patterns = []
                for pattern in patterns:
                    pattern_str = self._string_or_none(pattern)
                    if not pattern_str:
                        continue
                    rules.append(
                        {
                            "pattern": pattern_str,
                            "service": name,
                            "criticality": criticality,
                            "owner": owner or "",
                        }
                    )

        mappings = raw.get("mappings", [])
        if isinstance(mappings, list):
            for rule in mappings:
                if not isinstance(rule, dict):
                    continue
                pattern = self._string_or_none(rule.get("pattern"))
                service = self._string_or_none(rule.get("service"))
                if not pattern or not service:
                    continue
                rules.append(
                    {
                        "pattern": pattern,
                        "service": service,
                        "criticality": self._string_or_none(rule.get("criticality"))
                        or "medium",
                        "owner": self._string_or_none(rule.get("owner")) or "",
                    }
                )

        return rules

    @staticmethod
    def _add_bucket_file(
        bucket: dict[str, ServiceMatch],
        service: str,
        criticality: Criticality,
        filename: str,
        *,
        owner: str | None = None,
        ambiguous: bool = False,
        matched_patterns: list[str] | None = None,
    ) -> ServiceMatch:
        if service not in bucket:
            bucket[service] = ServiceMatch(
                service=service,
                owner=owner,
                criticality=criticality,
                matched_files=[],
                matched_patterns=[],
                ambiguous=ambiguous,
            )

        entry = bucket[service]
        if owner and not entry.owner:
            entry.owner = owner
        entry.matched_files.append(filename)
        if matched_patterns:
            for pattern in matched_patterns:
                if pattern not in entry.matched_patterns:
                    entry.matched_patterns.append(pattern)
        entry.ambiguous = entry.ambiguous or ambiguous
        return entry

    @staticmethod
    def _string_or_none(value: object) -> str | None:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        if value is None:
            return None
        return str(value)

    @staticmethod
    def _resolve_path(path: str) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            return str(candidate)
        return str(Path(__file__).resolve().parents[2] / candidate)
