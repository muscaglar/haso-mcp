"""Repository rules that a machine can check (see docs/ENGINEERING.md)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "haso_mcp"
MAX_SOURCE_LINES = 400

_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\."),  # JWT-shaped tokens
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),  # Google API keys
    re.compile(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b"),
]
_TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".txt",
    ".cfg",
    ".ini",
    ".service",
}
_ALLOWED_PRIVATE_ADDRESSES = ("10.0.0.0", "192.168.0.0", "192.168.1.", "172.16.0.0")


def _tracked_text_files() -> list[Path]:
    skip = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "htmlcov", "dist"}
    return [
        path
        for path in REPO.rglob("*")
        if path.is_file()
        and path.suffix in _TEXT_SUFFIXES
        and not skip.intersection(path.relative_to(REPO).parts)
    ]


def test_source_files_stay_small() -> None:
    too_long = {
        str(path.relative_to(REPO)): count
        for path in SRC.rglob("*.py")
        if (count := len(path.read_text(encoding="utf-8").splitlines())) > MAX_SOURCE_LINES
    }
    assert not too_long, f"split these modules (limit {MAX_SOURCE_LINES} lines): {too_long}"


def test_no_catch_all_module_names() -> None:
    banned = {"utils.py", "helpers.py", "common.py", "misc.py", "manager.py"}
    offenders = [str(p.relative_to(REPO)) for p in SRC.rglob("*.py") if p.name in banned]
    assert not offenders, f"give these modules a name that says what they do: {offenders}"


def test_no_secrets_or_private_addresses_in_the_repository() -> None:
    offenders: list[str] = []
    for path in _tracked_text_files():
        if path == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), 1):
            if any(allowed in line for allowed in _ALLOWED_PRIVATE_ADDRESSES):
                continue
            if any(pattern.search(line) for pattern in _SECRET_PATTERNS):
                offenders.append(f"{path.relative_to(REPO)}:{number}")
    assert not offenders, f"possible secret or private address committed: {offenders}"
