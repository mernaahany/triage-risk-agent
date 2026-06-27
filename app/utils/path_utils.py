from __future__ import annotations

from fnmatch import fnmatch


def matches_any(path: str, patterns: list[str]) -> bool:
    normalized = path.replace("\\", "/")
    return any(fnmatch(normalized, pattern.replace("\\", "/")) for pattern in patterns)


def is_docs_path(path: str) -> bool:
    normalized = path.replace("\\", "/").strip()
    upper = normalized.upper()
    return (
        normalized.startswith("docs/")
        or upper.startswith("README")
        or upper.startswith("CHANGELOG")
        or normalized.endswith(".md")
        or normalized.endswith(".markdown")
    )


def is_docs_only(paths: list[str]) -> bool:
    if not paths:
        return False

    return all(is_docs_path(p) for p in paths)
