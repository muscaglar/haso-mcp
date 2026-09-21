"""Small AST queries over source text, shared by the architecture meta-tests."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"


def source_files() -> list[Path]:
    """Every Python file under src/, sorted."""
    return sorted(SRC.rglob("*.py"))


def module_name(path: Path) -> str:
    """Dotted module name of a file under src/ (`haso_house.ha.commands`)."""
    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(part for part in parts if part != "__init__")


def is_inside(path: Path, *packages: str) -> bool:
    """Whether the file is one of `packages` or lives below one of them."""
    name = module_name(path)
    return any(name == package or name.startswith(package + ".") for package in packages)


def string_literals(source: str) -> Iterator[str]:
    """Every string constant in the source, docstrings included."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def called_attributes(source: str) -> Iterator[str]:
    """The attribute name of every `something.name(...)` call."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            yield node.func.attr


def called_names(source: str) -> Iterator[str]:
    """The name of everything that is called: `Name(...)` and the last part of `a.b.Name(...)`."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                yield node.func.id
            elif isinstance(node.func, ast.Attribute):
                yield node.func.attr


def referenced_names(source: str) -> Iterator[str]:
    """Every bare name, attribute name and imported name the source mentions."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, ast.ImportFrom):
            yield from (alias.name for alias in node.names)


def imported_modules(source: str) -> Iterator[str]:
    """The dotted name of every module the source imports."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
