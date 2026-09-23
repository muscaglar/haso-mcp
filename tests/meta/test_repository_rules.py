"""Repository rules that a machine can check (see docs/ENGINEERING.md)."""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from functools import cache
from pathlib import Path

import pytest
import yaml

import haso_mcp

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
PACKAGES = ("haso_house", "haso_mcp")
MAX_SOURCE_LINES = 500
_EVERYWHERE = ""
_MUST_NOT_BE_COMMITTED = {
    "a private key": (r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", _EVERYWHERE),
    "a JWT-shaped token": (r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.", _EVERYWHERE),
    "a Google API key": (r"\bAIza[0-9A-Za-z_-]{30,}", _EVERYWHERE),
    "a private network address": (  # but for the network examples every document uses
        r"\b(?!10\.0\.0\.0|192\.168\.0\.0|192\.168\.1\.|172\.16\.0\.0)"
        r"(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b",
        _EVERYWHERE,
    ),
    "a path of a developer's machine": (
        r"(?<![\w.])/(?:Users|home|private/tmp|private/var)/[\w.-]+",
        _EVERYWHERE,
    ),
    # Stricter where somebody's own machine is most likely to be pasted: the deployment's .env.
    "any address at all, in an environment file": (r"\b\d{1,3}(?:\.\d{1,3}){3}\b", ".env"),
}
"""What no text file may hold: the pattern, and the file suffix it is limited to (or none)."""
_TEXT_SUFFIXES = {
    ".env",
    ".py",
    ".md",
    ".html",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".txt",
    ".cfg",
    ".ini",
    ".service",
}
_NOT_OURS = frozenset(
    {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "htmlcov", "dist"}
    | {".import_linter_cache", ".hypothesis"}
)
"""Directories nobody commits. They are not walked either: a virtual environment is thousands."""


@cache
def _tracked_text_files() -> tuple[Path, ...]:
    """Every text file git tracks, found once for all the rules.

    What is on one machine only (a coverage database, a local note, a file not added yet) is not
    read, so the gate says the same on a laptop as in CI. A source distribution is no checkout
    and has nothing to ask, so there the tree is walked.
    """
    found: list[Path] = []
    if (REPO / ".git").exists():
        # A fixed command, run by the git of whoever runs the tests; a git that fails is an error.
        listed = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO, text=True)  # noqa: S607
        found = [REPO / name for name in listed.split("\0") if name]
    else:
        for folder, below, names in os.walk(REPO):
            below[:] = [name for name in below if name not in _NOT_OURS]
            found += [Path(folder, name) for name in names]
    return tuple(path for path in found if path.suffix in _TEXT_SUFFIXES and path.is_file())


@cache
def _lines_of(path: Path) -> tuple[str, ...]:
    return tuple(path.read_text(encoding="utf-8", errors="ignore").splitlines())


def test_source_files_stay_small() -> None:
    too_long = {
        str(path.relative_to(REPO)): count
        for path in SRC.rglob("*.py")
        if (count := len(path.read_text(encoding="utf-8").splitlines())) > MAX_SOURCE_LINES
    }
    assert not too_long, f"split these modules (limit {MAX_SOURCE_LINES} lines): {too_long}"


@pytest.mark.parametrize("what", sorted(_MUST_NOT_BE_COMMITTED))
def test_no_secret_address_or_developers_path_is_committed(what: str) -> None:
    pattern, suffix = _MUST_NOT_BE_COMMITTED[what]
    forbidden = re.compile(pattern)
    offenders = [
        f"{path.relative_to(REPO)}:{number}"
        for path in _tracked_text_files()
        if path.suffix.endswith(suffix) and path != Path(__file__).resolve()
        for number, line in enumerate(_lines_of(path), 1)
        if forbidden.search(line)
    ]

    assert not offenders, f"{what} was committed: {offenders}"


def test_every_place_that_states_the_version_agrees() -> None:
    # The add-on installs the package: a manifest that is a version behind ships the wrong server.
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    addon = yaml.safe_load((REPO / "deploy/addon/config.yaml").read_text(encoding="utf-8"))

    assert haso_mcp.__version__ == project["version"] == addon["version"]


def test_every_top_level_module_has_a_place_in_the_layer_contract() -> None:
    # A module the contract does not name would sit outside the layering without anybody noticing.
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = config["tool"]["importlinter"]["contracts"]
    layers = next(contract["layers"] for contract in contracts if contract["id"] == "layers")
    placed = {name.strip(" ()") for layer in layers for name in layer.split("|")}

    unplaced = [
        f"{package}.{child.stem}"
        for package in PACKAGES
        for child in sorted((SRC / package).iterdir())
        if (child.suffix == ".py" or (child / "__init__.py").is_file())
        and child.stem != "__init__"
        and f"{package}.{child.stem}" not in placed
    ]
    assert not unplaced, f"add these to the layers contract in pyproject.toml: {unplaced}"
