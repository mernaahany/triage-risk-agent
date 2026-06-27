from __future__ import annotations

from langchain_core.tools import tool

from app.core.risk_scorer import RiskScorer
from app.core.selector import TestSelector
from app.core.service_mapper import ServiceMapper
from app.core.test_catalog import TestCatalog
from app.models import ChangedFile


service_mapper = ServiceMapper()
test_catalog = TestCatalog()
risk_scorer = RiskScorer()
selector = TestSelector(catalog=test_catalog)


@tool
def map_files_to_services(file_paths: list[str]) -> list[dict]:
    """Map changed file paths to impacted services."""
    files = [ChangedFile(filename=p) for p in file_paths]
    matches = service_mapper.map_files(files)
    return [m.model_dump() for m in matches]


@tool
def get_tests_for_services(service_names: list[str]) -> list[dict]:
    """Return owned tests for the given services."""
    return [test.model_dump() for test in test_catalog.tests_for_services(service_names)]


@tool
def score_risk(
    file_paths: list[str], service_names: list[str], candidate_tests: list[str]
) -> dict:
    """Score risk for a change set."""
    files = [ChangedFile(filename=p) for p in file_paths]
    matches = service_mapper.map_files(files)
    filtered = matches
    if service_names:
        filtered = [
            m
            for m in matches
            if m.service in service_names or m.service == "unmapped"
        ]
    normalized_tests = [_normalize_test_id(test) for test in candidate_tests]
    total, breakdowns, details = risk_scorer.score(filtered, files, normalized_tests)
    return {
        "risk_score": total,
        "risk_band": risk_scorer.classify(total),
        "breakdown": [b.model_dump() for b in breakdowns],
        "details": details,
    }


@tool
def select_minimal_test_set(
    file_paths: list[str], risk_score: int, service_names: list[str]
) -> dict:
    """Select the minimal useful test set for a PR."""
    files = [ChangedFile(filename=p) for p in file_paths]
    matches = service_mapper.map_files(files)
    if service_names:
        matches = [m for m in matches if m.service in service_names or m.service == "unmapped"]
    selected = selector.select(risk_score, matches, files)
    return selected.model_dump()


def _normalize_test_id(test: object) -> str:
    if isinstance(test, str):
        return test
    if isinstance(test, dict):
        for key in ("test_id", "id", "name"):
            value = test.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    value = getattr(test, "test_id", None) or getattr(test, "id", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return str(test)
