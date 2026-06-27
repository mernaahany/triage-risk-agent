from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.models import TestCaseMeta
from app.utils.json_loader import load_yaml


@dataclass
class TestCatalog:
    """Test catalog loader and query interface.

    Supports both the current legacy service-owned YAML layout and a more
    detailed UiPath Test Manager export with explicit test metadata.
    """

    __test__ = False

    test_file: str = "configs/test_ownership.yaml"
    tests: list[TestCaseMeta] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        raw = load_yaml(self._resolve_path(self.test_file)) or {}
        self._tests_by_id: dict[str, TestCaseMeta] = {}
        self._service_priority: dict[str, str] = {}
        self._service_requirements: dict[str, set[str]] = defaultdict(set)
        self._service_aliases: dict[str, str] = {}
        self._smoke_ids: set[str] = set()
        self._fallback_ids: set[str] = set()

        self._load(raw)
        self.tests = list(self._tests_by_id.values())

    def tests_for_services(self, services: list[str]) -> list[TestCaseMeta]:
        """Get tests owned by services."""
        selected: list[TestCaseMeta] = []
        seen: set[str] = set()
        for service in services:
            canonical = self._canonical_service(service)
            for test in self.tests:
                if test.service != canonical or test.test_id in seen:
                    continue
                seen.add(test.test_id)
                selected.append(test)
        return selected

    def tests_for_requirements(self, requirement_keys: list[str]) -> list[TestCaseMeta]:
        """Get tests that verify specific requirements."""
        selected: list[TestCaseMeta] = []
        seen: set[str] = set()
        requirements = set(requirement_keys)

        for test in self.tests:
            matches_requirement = False
            if test.requirement_key and test.requirement_key in requirements:
                matches_requirement = True
            elif test.service in self._service_requirements:
                if self._service_requirements[test.service].intersection(requirements):
                    matches_requirement = True

            if matches_requirement and test.test_id not in seen:
                seen.add(test.test_id)
                selected.append(test)

        return selected

    def service_priority(self, service: str) -> str:
        """Get service priority level."""
        return self._service_priority.get(self._canonical_service(service), "medium")

    def smoke(self) -> list[TestCaseMeta]:
        """Get smoke tests."""
        return [test for test in self.tests if test.is_smoke or test.test_id in self._smoke_ids]

    def fallback(self) -> list[TestCaseMeta]:
        """Get fallback tests."""
        return [
            test
            for test in self.tests
            if test.is_fallback or test.test_id in self._fallback_ids
        ]

    def test_ids_for_services(self, services: list[str]) -> list[str]:
        """Compatibility helper that returns only test IDs."""
        return [test.test_id for test in self.tests_for_services(services)]

    def test_ids_for_requirements(self, requirement_keys: list[str]) -> list[str]:
        """Compatibility helper that returns only test IDs."""
        return [test.test_id for test in self.tests_for_requirements(requirement_keys)]

    def smoke_ids(self) -> list[str]:
        """Compatibility helper that returns smoke test IDs."""
        return [test.test_id for test in self.smoke()]

    def fallback_ids(self) -> list[str]:
        """Compatibility helper that returns fallback test IDs."""
        return [test.test_id for test in self.fallback()]

    def _load(self, raw: dict[str, Any]) -> None:
        tests_root = raw.get("tests")
        if isinstance(tests_root, list):
            self._load_test_records(tests_root, default_service=None, default_priority=None)

        services = raw.get("services", {})
        if isinstance(services, dict):
            for service, config in services.items():
                if isinstance(config, dict):
                    priority = self._string_or_none(config.get("priority"))
                    requirements = self._normalize_strings(config.get("requirements", []))
                    aliases = self._normalize_strings(config.get("aliases", []))
                    canonical = self._canonical_name(service)
                    self._service_priority[canonical] = priority or "medium"
                    self._service_requirements[canonical].update(requirements)
                    for alias in aliases:
                        self._service_aliases[self._canonical_name(alias)] = canonical
                    self._load_test_records(
                        config.get("tests", []),
                        default_service=canonical,
                        default_priority=priority,
                        default_requirement_key=requirements[0] if len(requirements) == 1 else None,
                    )
                elif isinstance(config, list):
                    self._load_test_records(config, default_service=service, default_priority=None)

        smoke_root = raw.get("smoke_tests", [])
        self._load_flagged_records(smoke_root, flag="smoke")

        fallback_root = raw.get("global_fallback_tests", [])
        self._load_flagged_records(fallback_root, flag="fallback")

    def _load_test_records(
        self,
        records: list[Any],
        *,
        default_service: str | None,
        default_priority: str | None,
        default_requirement_key: str | None = None,
    ) -> None:
        for record in records:
            test = self._parse_record(
                record,
                default_service=default_service,
                default_priority=default_priority,
                default_requirement_key=default_requirement_key,
            )
            self._register_test(test)

    def _load_flagged_records(self, records: list[Any], *, flag: str) -> None:
        for record in records:
            test = self._parse_record(record, default_service=flag, default_priority=None)
            if flag == "smoke":
                test.is_smoke = True
                self._smoke_ids.add(test.test_id)
            elif flag == "fallback":
                test.is_fallback = True
                self._fallback_ids.add(test.test_id)
            self._register_test(test)

    def _parse_record(
        self,
        record: Any,
        *,
        default_service: str | None,
        default_priority: str | None,
        default_requirement_key: str | None = None,
    ) -> TestCaseMeta:
        if isinstance(record, TestCaseMeta):
            return record.model_copy()

        if isinstance(record, str):
            return TestCaseMeta(
                test_id=record,
                service=default_service or "unknown",
                priority=default_priority,
                requirement_key=default_requirement_key,
            )

        if isinstance(record, dict):
            test_id = self._first_str(record, ("test_id", "id", "key", "name")) or "unknown"
            tags = self._normalize_strings(record.get("tags", []))
            if isinstance(record.get("tags"), str):
                tags = [tag.strip() for tag in record["tags"].split(",") if tag.strip()]

            duration = record.get("duration")
            if isinstance(duration, str):
                try:
                    duration = float(duration) if "." in duration else int(duration)
                except ValueError:
                    duration = None

            return TestCaseMeta(
                test_id=test_id,
                name=self._string_or_none(record.get("name")),
                service=self._string_or_none(record.get("service")) or default_service or "unknown",
                requirement_key=self._string_or_none(record.get("requirement_key"))
                or default_requirement_key,
                priority=self._string_or_none(record.get("priority")) or default_priority,
                is_smoke=bool(record.get("smoke", record.get("is_smoke", False))),
                is_fallback=bool(record.get("is_fallback", False)),
                automation_type=self._string_or_none(record.get("automation_type")),
                duration=duration if isinstance(duration, (int, float)) else None,
                tags=tags,
                owner=self._string_or_none(record.get("owner")),
                criticality=self._string_or_none(record.get("criticality")),
            )

        return TestCaseMeta(
            test_id=str(record),
            service=default_service or "unknown",
            priority=default_priority,
            requirement_key=default_requirement_key,
        )

    def _register_test(self, test: TestCaseMeta) -> None:
        existing = self._tests_by_id.get(test.test_id)
        if existing is None:
            self._tests_by_id[test.test_id] = test
            return

        merged = existing.model_copy()
        for field_name, value in test.model_dump().items():
            if field_name in {"tags"}:
                merged_tags = list(dict.fromkeys([*merged.tags, *test.tags]))
                merged.tags = merged_tags
                continue
            if field_name == "service":
                if merged.service in {"unknown", "smoke", "fallback"} and value not in {
                    "unknown",
                    "smoke",
                    "fallback",
                }:
                    merged.service = value
                continue
            if value is not None and value != [] and value != "":
                setattr(merged, field_name, value)
        merged.is_smoke = existing.is_smoke or test.is_smoke
        merged.is_fallback = existing.is_fallback or test.is_fallback
        self._tests_by_id[test.test_id] = merged

    @staticmethod
    def _normalize_strings(values: Any) -> list[str]:
        if isinstance(values, list):
            return [str(value) for value in values if str(value).strip()]
        if isinstance(values, str):
            return [part.strip() for part in values.split(",") if part.strip()]
        return []

    @staticmethod
    def _first_str(record: dict[str, Any], keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = record.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _string_or_none(value: Any) -> str | None:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        if value is None:
            return None
        return str(value)

    def _canonical_service(self, service: str) -> str:
        canonical = self._canonical_name(service)
        return self._service_aliases.get(canonical, canonical)

    @staticmethod
    def _canonical_name(service: str) -> str:
        return service.strip().lower() if isinstance(service, str) else str(service)

    @staticmethod
    def _resolve_path(path: str) -> str:
        candidate = Path(path)
        if candidate.is_absolute():
            return str(candidate)
        return str(Path(__file__).resolve().parents[2] / candidate)
