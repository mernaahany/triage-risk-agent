from __future__ import annotations

from pathlib import Path

from app.core.service_mapper import ServiceMapper
from app.models import ChangedFile


def test_service_mapper_handles_docs_readme_and_renames() -> None:
    mapping_file = Path(__file__).resolve().parents[1] / "configs" / "service_map.yaml"
    mapper = ServiceMapper(mapping_file=str(mapping_file))

    matches = mapper.map_files(
        [
            ChangedFile(filename="README.md"),
            ChangedFile(filename="docs/guide.md"),
            ChangedFile(
                filename="backend/auth/app.py",
                previous_filename="README.md",
                status="renamed",
            ),
        ]
    )

    by_service = {match.service: match for match in matches}

    assert by_service["docs"].ambiguous is True
    assert "README*" in by_service["docs"].matched_patterns
    assert "docs/guide.md" in by_service["docs"].matched_files

    assert by_service["auth"].ambiguous is True
    assert "backend/auth/app.py" in by_service["auth"].matched_files
    assert "README.md" in by_service["auth"].matched_files
