"""AGENTS.md is what a newcomer reads first: it stays one page, and whatever it names exists.

A path that has moved, a renamed test or class, a renumbered section, a count that has grown or a
test directory the map does not lead to would send that reader looking for something that is not
there, which costs more than having no guide at all.
"""

from __future__ import annotations

import re
import tomllib
from fnmatch import fnmatch

import pytest

from haso_house.domain import HouseService
from haso_mcp.app import cli
from tests.meta.source_scan import REPO, SRC

TESTS = REPO / "tests"
GUIDE = (REPO / "AGENTS.md").read_text(encoding="utf-8")
FLOWED = " ".join(GUIDE.split())
"""The guide as one line: a phrase that is broken across two lines still reads as one."""

MAX_LINES = 200
MAX_WIDTH = 120
"""A table row is one line, so this is also the widest a table can be."""

_PATH = re.compile(
    r"(?<![\w./-])((?:src|tests|docs|deploy|examples|\.github)/[\w./-]*[\w/]"
    r"|[A-Z]+\.md|Makefile|pyproject\.toml)"
)
_TEST = re.compile(r"(tests/[\w/]+\.py)|::(test_\w+)")
"""A test file, or a test of the file named last before it."""
_HEADINGS = re.compile(r'`([\w./]+\.md)`((?:,? (?:and |or )?"[^"]+")+)')
"""A document followed by the beginnings of its headings: `docs/X.md` "3. Tools", "4. Resources"."""
_MAKE_TARGET = re.compile(r"(?:`|^)make ([\w-]+)", re.MULTILINE)
_COMMAND = re.compile(r"(?:`|bin/)haso-mcp ([a-z][\w-]*)")
_MAP_ROW = re.compile(r"^\| `(src/[\w/]+)/` \| [^|]+ \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
"""A row of the map: the package directory, what it owns, the files to open first, its tests."""
_QUOTED = re.compile(r"`([^`\n]+)`")
"""Whatever stands between two back quotes of ONE line: a quoted span is never broken."""
_COUNT = re.compile(r"\b(\d+) (services|import contracts)\b")
_CONTRACT_ID = re.compile(r"[a-z]+(?:-[a-z]+){2,}")
"""How pyproject.toml spells the id of an import contract; `layers` is the one plain word."""
_CODE_NAME = re.compile(r"`(_?[A-Za-z]\w*(?:\.\w+)*)(?:\(\))?`")
"""A back-quoted class, constant, function or dotted name: `ReadService`, `CallGuard.admit`."""
_PLACED = re.compile(r"`(_?[A-Za-z]\w*)(?:\(\))?` (?:in|of) `((?:src|tests)/[\w/]+\.py)`")
"""A name and the file the guide says it lives in: `_ROWS` in `src/haso_house/service_table.py`."""
_FILE_SUFFIXES = (".md", ".py", ".toml", ".yaml", ".txt")
_NOT_OURS = frozenset({"COVERAGE_FILE"})
"""Names the guide uses that belong to a tool, not to this code base."""


def _the_map() -> dict[str, tuple[list[str], list[str]]]:
    """Per package directory of the map: the files to open first, and its test directories."""
    return {
        directory: (_QUOTED.findall(first), _QUOTED.findall(tests))
        for directory, first, tests in _MAP_ROW.findall(GUIDE)
    }


def _words_of_the_code() -> set[str]:
    """Every word of the Python sources, of pyproject.toml and of the Makefile; not of this file."""
    files = [*SRC.rglob("*.py"), *TESTS.rglob("*.py"), REPO / "pyproject.toml", REPO / "Makefile"]
    own = TESTS / "meta" / "test_agents_guide.py"
    return {
        word
        for file in files
        if file != own
        for word in re.findall(r"\w+", file.read_text(encoding="utf-8"))
    }


def test_the_guide_stays_one_page_and_no_line_is_wider_than_a_table_may_be() -> None:
    # A limit kept by hand is not kept. The guide routes, the documents explain.
    lines = GUIDE.splitlines()
    wide = [number for number, line in enumerate(lines, 1) if len(line) > MAX_WIDTH]

    assert len(lines) <= MAX_LINES, f"cut something: the guide has at most {MAX_LINES} lines"
    assert not wide, f"wider than {MAX_WIDTH} characters: lines {wide}"


def test_every_path_the_guide_names_is_in_the_tree() -> None:
    named = set(_PATH.findall(GUIDE))

    assert len(named) > 50, "the pattern no longer matches how the guide writes a path"
    assert not sorted(path for path in named if not (REPO / path).exists())


def test_every_test_the_guide_names_is_defined_in_the_file_it_names() -> None:
    missing: list[str] = []
    file = ""
    for path, test in _TEST.findall(GUIDE):
        file = path or file
        if test and f"def {test}(" not in (REPO / file).read_text(encoding="utf-8"):
            missing.append(f"{file}::{test}")

    assert "::test_" in GUIDE and not missing


def test_every_heading_the_guide_quotes_begins_a_heading_of_that_document() -> None:
    quoted = _HEADINGS.findall(FLOWED)
    missing = [
        f"{document}: {title}"
        for document, titles in quoted
        for title in re.findall(r'"([^"]+)"', titles)
        if not any(
            line.lstrip("#").strip().startswith(title)
            for line in (REPO / document).read_text(encoding="utf-8").splitlines()
            if line.startswith("#")
        )
    ]

    assert len(quoted) > 20, "the pattern no longer matches how the guide quotes a heading"
    assert not missing


def test_every_make_target_the_guide_names_is_in_the_makefile() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    named = set(_MAKE_TARGET.findall(GUIDE))

    assert named and named <= set(re.findall(r"^([\w-]+):", makefile, re.MULTILINE))


def test_every_command_the_guide_names_is_one_the_command_line_has() -> None:
    named = sorted(set(_COMMAND.findall(GUIDE)))
    strangers: list[str] = []
    for command in named:
        with pytest.raises(SystemExit) as ended:  # argparse: 0 after a help, 2 for a stranger
            cli.parse([command, "--help"])
        if ended.value.code != 0:
            strangers.append(command)

    assert named and not strangers


def test_the_package_map_is_exactly_the_package_directories_under_src() -> None:
    rows = _the_map()
    packages = {init.parent.relative_to(REPO).as_posix() for init in SRC.rglob("__init__.py")}

    assert set(rows) == packages, "a directory without a row, or a row without a directory"
    for directory, (first, _) in rows.items():
        assert first and all((REPO / directory / file).is_file() for file in first), directory


def test_the_guide_leads_to_every_test_directory_and_to_none_that_is_gone() -> None:
    # A test directory is a GROUPING, not the mirror of a module path, so nobody can derive it.
    directories = {path.name for path in TESTS.iterdir() if path.is_dir() and path.name[0] != "_"}
    patterns = [pattern for _, tests in _the_map().values() for pattern in tests]
    led_to = {name for name in directories if any(fnmatch(name, pattern) for pattern in patterns)}
    named = set(re.findall(r"`tests/(\w+)", GUIDE))

    assert not [p for p in patterns if not any(fnmatch(name, p) for name in directories)]
    assert not sorted(directories - led_to - named), "a test directory the guide never mentions"


def test_every_count_and_every_import_contract_the_guide_states_is_the_one_in_the_code() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = {contract["id"] for contract in pyproject["tool"]["importlinter"]["contracts"]}
    quoted = set(_QUOTED.findall(GUIDE))
    stated = {(what, int(count)) for count, what in _COUNT.findall(FLOWED)}

    assert stated == {("services", len(HouseService)), ("import contracts", len(contracts))}
    assert contracts <= quoted, "a contract of pyproject.toml the guide does not name"
    assert {name for name in quoted if _CONTRACT_ID.fullmatch(name)} <= contracts


def test_every_code_name_the_guide_uses_is_in_the_code_and_in_the_file_it_is_placed_in() -> None:
    # Loose on purpose: a renamed class or constant goes red, a common word such as `call` cannot.
    words = _words_of_the_code()
    prose = [line for line in GUIDE.splitlines() if not line.startswith("```")]
    named = {
        name
        for name in _CODE_NAME.findall(GUIDE)
        if not name.endswith(_FILE_SUFFIXES) and name not in _NOT_OURS
    }
    placed = _PLACED.findall(FLOWED)
    misplaced = [
        f"{name} is not in {path}"
        for name, path in placed
        if name not in re.findall(r"\w+", (REPO / path).read_text(encoding="utf-8"))
    ]

    assert not [line for line in prose if line.count("`") % 2], "a broken quoted span hides names"
    assert len(named) > 60, "the pattern no longer matches how the guide writes a code name"
    assert len(placed) > 10, "the pattern no longer matches how the guide places a name"
    assert not sorted(name for name in named if not words.issuperset(name.split(".")))
    assert not misplaced
