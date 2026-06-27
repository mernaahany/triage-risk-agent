from __future__ import annotations

from dataclasses import dataclass

from app.config import settings
from app.core.test_catalog import TestCatalog
from app.models import ChangedFile, SelectedTests, ServiceMatch
from app.utils.path_utils import is_docs_only


@dataclass
class TestSelector:
    """Deterministically selects minimal useful test set for PR.

    Selection strategy:
    1. If docs-only: return empty (or smoke tests only).
    2. If no impacted services mapped: return fallback tests.
    3. If large diff (>max_changed_files_for_minimal): smoke + impacted.
    4. If high/medium risk: smoke + impacted.
    5. If low risk: impacted tests only.
    6. Cap total at max_impacted_tests.
    """

    __test__ = False

    catalog: TestCatalog
    max_impacted_tests: int = 20
    max_changed_files_for_minimal: int = 12
    medium_risk_threshold: int = settings.selector_medium_risk_threshold
    high_risk_threshold: int = settings.selector_high_risk_threshold

    def select(
        self,
        risk_score: int,
        services: list[ServiceMatch],
        files: list[ChangedFile],
    ) -> SelectedTests:
        """Select tests based on risk, file count, and impacted services.

        Args:
            risk_score: Overall risk score (0-100).
            services: Impacted services.
            files: Changed files.

        Returns:
            SelectedTests with decision rationale.
        """
        paths = [f.filename for f in files]

        # No files: use fallback
        if not paths:
            return SelectedTests(
                tests=self.catalog.fallback_ids(),
                strategy="fallback",
                reason="No changed files detected.",
            )

        # Docs only: minimal/no app tests
        if is_docs_only(paths):
            smoke_tests = self.catalog.smoke()
            return SelectedTests(
                tests=[test.test_id for test in smoke_tests],  # smoke only for docs changes
                strategy="docs_only",
                reason="Documentation-only changes; running smoke tests only.",
            )

        # Get tests for impacted services
        service_names = [s.service for s in services if s.service != "unmapped"]
        impacted = [test.test_id for test in self.catalog.tests_for_services(service_names)]

        # No impacted tests found: use fallback
        if not impacted:
            return SelectedTests(
                tests=self.catalog.fallback_ids(),
                strategy="fallback",
                reason="No owned tests found for impacted services; using fallback.",
            )

        # Large diff: smoke + impacted
        if len(files) > self.max_changed_files_for_minimal:
            tests = self._dedupe(
                [test.test_id for test in self.catalog.smoke()] + impacted
            )
            return SelectedTests(
                tests=tests[: self.max_impacted_tests],
                strategy="extended_due_to_diff_size",
                reason=(
                    f"Large diff ({len(files)} files); running smoke + impacted tests."
                ),
            )

        # High risk: smoke + impacted
        if risk_score >= self.high_risk_threshold:
            tests = self._dedupe(
                [test.test_id for test in self.catalog.smoke()] + impacted
            )
            return SelectedTests(
                tests=tests[: self.max_impacted_tests],
                strategy="high_risk",
                reason="High-risk change; running smoke + impacted tests.",
            )

        # Medium risk: smoke + impacted
        if risk_score >= self.medium_risk_threshold:
            tests = self._dedupe(
                [test.test_id for test in self.catalog.smoke()] + impacted
            )
            return SelectedTests(
                tests=tests[: self.max_impacted_tests],
                strategy="medium_risk",
                reason="Medium-risk change; running smoke + impacted tests.",
            )

        # Low risk: impacted only
        return SelectedTests(
            tests=impacted[: self.max_impacted_tests],
            strategy="minimal",
            reason="Low-risk change; running only impacted tests.",
        )

    @staticmethod
    def _dedupe(items: list[str]) -> list[str]:
        """Deduplicate list while preserving order.

        Args:
            items: List of items.

        Returns:
            Deduplicated list.
        """
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out
