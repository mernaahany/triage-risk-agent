from __future__ import annotations

from pathlib import Path

from app.core.risk_scorer import RiskScorer
from app.models import ChangedFile, Criticality, ServiceMatch


def test_risk_scorer_penalizes_config_and_ci_changes() -> None:
    rules_file = Path(__file__).resolve().parents[1] / "configs" / "risk_rules.yaml"
    scorer = RiskScorer(rules_file=str(rules_file))

    score, breakdown, details = scorer.score(
        [
            ServiceMatch(
                service="ci",
                criticality=Criticality.high,
                matched_files=[".github/workflows/triage.yml"],
            )
        ],
        [ChangedFile(filename=".github/workflows/triage.yml", additions=12, deletions=4)],
        ["TAP-24"],
    )

    assert 0 <= score <= 100
    assert breakdown[0].service == "ci"
    assert details["ci_changes"] is True
    assert details["service_component"] > 0
