from __future__ import annotations

from pathlib import Path

from app.core.test_catalog import TestCatalog
from app.models import TestCaseMeta


def test_catalog_returns_typed_test_metadata() -> None:
    catalog_file = Path(__file__).resolve().parents[1] / "configs" / "test_ownership.yaml"
    catalog = TestCatalog(test_file=str(catalog_file))

    auth_tests = catalog.tests_for_services(["auth"])
    assert auth_tests
    assert all(isinstance(test, TestCaseMeta) for test in auth_tests)
    assert [test.test_id for test in auth_tests] == ["TAP-1", "TAP-5", "TAP-8"]

    smoke_tests = catalog.smoke()
    assert all(isinstance(test, TestCaseMeta) for test in smoke_tests)
    assert {test.test_id for test in smoke_tests} == {"TAP-1", "TAP-2", "TAP-6"}

    req_tests = catalog.tests_for_requirements(["REQ-LOGIN-1"])
    assert [test.test_id for test in req_tests] == ["TAP-1", "TAP-5", "TAP-8"]
