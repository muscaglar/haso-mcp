"""Repository rules that a machine can check (see docs/ENGINEERING.md)."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import haso_mcp

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
PACKAGES = ("haso_house", "haso_mcp")
MAX_SOURCE_LINES = 500
_LOCAL_PATH = re.compile(r"(?<![\w.])/(?:Users|home|private/tmp|private/var)/[\w.-]+")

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
    skip |= {".import_linter_cache", ".hypothesis"}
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


def test_both_import_packages_exist_and_are_typed() -> None:
    for package in PACKAGES:
        assert (SRC / package / "__init__.py").is_file(), package
        assert (SRC / package / "py.typed").is_file(), package


def test_no_path_of_a_developers_machine_is_committed() -> None:
    offenders: list[str] = []
    for path in _tracked_text_files():
        if path == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), 1):
            if _LOCAL_PATH.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{number}")
    assert not offenders, f"a local filesystem path was committed: {offenders}"


def test_every_package_says_what_it_is_for_and_names_what_it_exports() -> None:
    # docs/ENGINEERING.md section 1: a package's `__init__.py` is its small public surface. It
    # may re-export the names other packages use, and then it lists them in `__all__`.
    offenders: list[str] = []
    for path in SRC.rglob("__init__.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstring = ast.get_docstring(tree) or ""
        imports = any(isinstance(node, ast.Import | ast.ImportFrom) for node in tree.body)
        names_them = any(
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
            )
            for node in tree.body
        )
        if len(docstring.split()) < 20 or (imports and not names_them):
            offenders.append(str(path.relative_to(REPO)))
    assert not offenders, (
        f"give these packages a paragraph of docstring, and `__all__` if they import: {offenders}"
    )


def test_the_package_version_matches_the_project_metadata() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert haso_mcp.__version__ == project["version"]


def test_every_top_level_module_has_a_place_in_the_layer_contract() -> None:
    # Planned modules are OPTIONAL layers, so a module under an unexpected name would otherwise
    # sit outside the layering without anybody noticing.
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
