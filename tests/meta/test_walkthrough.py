"""docs/walkthrough.html is what a newcomer reads in twenty minutes, so whatever it names exists.

The page marks what it claims: `data-path` a file of the tree, `data-cli` a subcommand, `data-key`
a key of a file an owner edits (`file:dotted.key`), `data-event`, `data-metric`, `data-reason` and
`data-tool` a name of their catalogue, `data-count` a number of the code, `data-example` a whole
example file, `data-xfail` a known bug kept as a strict expected failure. A page that loads
anything from the network, or a figure a screen reader cannot describe, fails here too.
"""

from __future__ import annotations

import copy
import re
import tomllib
from collections.abc import Callable, Mapping
from functools import cache
from html.parser import HTMLParser
from typing import Any, cast

import pytest
import yaml
from pydantic import ValidationError

from haso_house.domain import (
    HasoError,
    HouseService,
    Mount,
    ReasonCode,
    tools_of,
)
from haso_house.household import parse_household
from haso_house.keys import parse_clients
from haso_house.policy import parse_policy
from haso_house.ports import LogEvent, MetricName
from haso_mcp.app import cli
from haso_mcp.config import Settings
from tests.cli.drafts import keys_that_open_more_when_cut
from tests.meta.source_scan import REPO

PAGE = REPO / "docs" / "walkthrough.html"
_FETCHING_TAGS = frozenset(
    {"link", "img", "iframe", "object", "embed", "audio", "video", "source", "track", "base"}
)
"""Elements whose only job is to load something: the page has no use for one."""
_VOID = frozenset({"meta", "input", "br", "hr"}) | _FETCHING_TAGS
"""Elements that never get an end tag, so they are never counted as open."""
_NOT_A_SHAPE = frozenset({"style", "script", "foreignobject"})
_ELSEWHERE = re.compile(r"https?:|^\s*//|@import|url\(\s*['\"]?(?!#)", re.IGNORECASE)
"""An attribute value or a style rule that leaves the page; `url(#marker)` stays inside it."""
_SCRIPT_REACHES_OUT = re.compile(
    r"https?:|fetch\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|import\(|importScripts"
)
_PROBE: list[list[object]] = [[]]
"""A value no key of any file accepts, so that only the key's NAME decides what a loader says."""
_UNKNOWN_KEY = ("is not a known key", "does not know", "Extra inputs are not permitted")
"""How the loaders of clients.yaml, of policy.yaml, and of the other two refuse a key."""
_LOADERS: Mapping[str, Callable[[Any], object]] = {
    "settings": Settings.model_validate,
    "policy": parse_policy,
    "clients": parse_clients,
    "household": parse_household,
}


class _Page(HTMLParser):
    """The page as the checks need it: every element, the raw style and script, marked text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict[str, str]]] = []
        self.raw: dict[str, list[str]] = {"style": [], "script": []}
        self.inside_svg: list[set[str]] = []
        self.text: dict[tuple[str, str], str] = {}
        self._open: list[str] = []
        self._marked: list[tuple[int, tuple[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        self.elements.append((tag, attributes))
        if "svg" in self._open:
            self.inside_svg[-1].add(tag)
        if tag == "svg":
            self.inside_svg.append(set())
        for mark in ("data-count", "data-example"):
            if mark in attributes:
                self._marked.append((len(self._open), (mark, attributes[mark])))
        if tag not in _VOID:
            self._open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._open:
            del self._open[len(self._open) - 1 - self._open[::-1].index(tag) :]
        self._marked = [(depth, mark) for depth, mark in self._marked if depth < len(self._open)]

    def handle_data(self, data: str) -> None:
        if self._open and self._open[-1] in self.raw:
            self.raw[self._open[-1]].append(data)
        for _, mark in self._marked:
            self.text[mark] = self.text.get(mark, "") + data

    def named(self, attribute: str) -> set[str]:
        """Every value the page gives `attribute`."""
        return {held[attribute] for _, held in self.elements if attribute in held}


def _read() -> _Page:
    page = _Page()
    page.feed(PAGE.read_text(encoding="utf-8"))
    return page


SOURCE = PAGE.read_text(encoding="utf-8")
READ = _read()
_CATALOGUES: Mapping[str, tuple[set[str], int]] = {
    "data-event": ({event.value for event in LogEvent}, 30),
    "data-metric": ({metric.value for metric in MetricName}, 8),
    "data-reason": ({reason.value for reason in ReasonCode}, 15),
    "data-tool": ({spec.name.value for mount in Mount for spec in tools_of(mount)}, 15),
}
"""Per marking attribute: the names the code has, and how many of them the page names at least."""


def test_every_path_the_page_names_is_in_the_tree() -> None:
    named = READ.named("data-path")

    assert len(named) > 100 and len(READ.named("data-cli")) >= 6, "the page marks less than it did"
    assert not sorted(path for path in named if not (REPO / path).exists())


def test_every_command_the_page_names_is_one_the_command_line_has() -> None:
    strangers: list[str] = []
    for command in sorted(READ.named("data-cli")):
        with pytest.raises(SystemExit) as ended:  # argparse: 0 after a help, 2 for a stranger
            cli.parse([command, "--help"])
        if ended.value.code != 0:
            strangers.append(command)

    assert not strangers


@pytest.mark.parametrize("attribute", sorted(_CATALOGUES))
def test_every_name_the_page_marks_is_in_its_catalogue(attribute: str) -> None:
    known, at_least = _CATALOGUES[attribute]
    named = READ.named(attribute)

    assert len(named) >= at_least, f"the page no longer marks its {attribute} names"
    assert not sorted(named - known)


@cache
def _printed(file: str) -> dict[str, Any]:
    """One of the four example files the page prints, as the owner's YAML, parsed once."""
    return cast("dict[str, Any]", yaml.safe_load(READ.text["data-example", file]))


def _example(file: str) -> dict[str, Any]:
    """A copy of that example, for a loader to read or a probe to be planted in."""
    return copy.deepcopy(_printed(file))


def _refusal(file: str, document: object) -> str:
    """What the REAL loader of `file` says of `document`; nothing when it loads."""
    try:
        _LOADERS[file](document)
    except (HasoError, ValidationError) as error:
        return str(error)
    return ""


def _planted(file: str, path: list[str]) -> dict[str, Any]:
    """The page's example of `file` with the probe at `path`; a list on the way means its first."""
    document = _example(file)
    at = document
    for name in path[:-1]:
        below: Any = at.setdefault(name, {})
        first: Any = cast("list[Any]", below)[0] if isinstance(below, list) else below
        at = cast("dict[str, Any]", first)
    at[path[-1]] = _PROBE
    return document


def _is_unknown(file: str, path: list[str]) -> bool:
    refusal = _refusal(file, _planted(file, path))
    return any(told in refusal for told in _UNKNOWN_KEY)


@pytest.mark.parametrize("file", sorted(_LOADERS))
def test_every_example_file_the_page_prints_is_one_the_real_loader_accepts(file: str) -> None:
    assert _refusal(file, _example(file)) == ""


def test_the_clients_file_the_page_prints_gives_no_key_more_when_it_is_cut_short() -> None:
    assert keys_that_open_more_when_cut(READ.text["data-example", "clients"]) == []


def test_every_key_the_page_names_is_one_the_real_loader_knows() -> None:
    wrong: list[str] = []
    for key in sorted(READ.named("data-key")):
        file, _, dotted = key.partition(":")
        path = dotted.split(".")
        stranger = [*path[:-1], f"{path[-1]}_nobody_knows"]
        if file not in _LOADERS or not dotted:
            wrong.append(f"{key} is not written as file:dotted.key")
        elif not _is_unknown(file, stranger):
            wrong.append(f"{key}: the probe cannot tell a known key from a stranger here")
        elif _is_unknown(file, path):
            wrong.append(f"{key} is a key the loader does not know")

    assert not wrong


def test_the_page_names_enough_keys_to_be_the_map_of_the_four_files() -> None:
    named = READ.named("data-key")

    assert {key.partition(":")[0] for key in named} == set(_LOADERS)
    assert len(named) > 60


def test_every_count_the_page_states_is_the_one_in_the_code() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    counted = {
        "tools": sum(len(tools_of(mount)) for mount in Mount),
        "mounts": len(Mount),
        "services": len(HouseService),
        "import-contracts": len(pyproject["tool"]["importlinter"]["contracts"]),
        "checks": len(re.findall(r"^\tuv run ", makefile, re.MULTILINE)),
    }
    stated = {what: text for (mark, what), text in READ.text.items() if mark == "data-count"}

    assert stated and set(stated) <= set(counted)
    assert stated == {what: str(counted[what]) for what in stated}


def test_the_known_bugs_the_page_lists_are_the_strict_expected_failures_of_the_suite() -> None:
    own = REPO / "tests" / "meta" / "test_walkthrough.py"
    marked = {
        path.relative_to(REPO).as_posix(): path.read_text(encoding="utf-8").count("xfail(")
        for path in (REPO / "tests").rglob("*.py")
        if path != own and "xfail(" in path.read_text(encoding="utf-8")
    }
    listed = [held["data-xfail"] for _, held in READ.elements if "data-xfail" in held]

    assert marked == {path: listed.count(path) for path in set(listed)}


def test_the_page_loads_nothing_from_the_network() -> None:
    fetching = [tag for tag, _ in READ.elements if tag in _FETCHING_TAGS]
    sourced = [tag for tag, held in READ.elements if tag == "script" and "src" in held]
    leaving = [
        f"{tag} {name}"
        for tag, held in READ.elements
        for name, value in held.items()
        if _ELSEWHERE.search(value)
    ]
    styled = [rule for rule in READ.raw["style"] if _ELSEWHERE.search(rule)]
    scripted = [code for code in READ.raw["script"] if _SCRIPT_REACHES_OUT.search(code)]

    assert READ.raw["style"] and READ.raw["script"], "the parser no longer sees the two blocks"
    assert not (fetching or sourced or leaving or styled or scripted)


def test_the_fragment_markers_stand_around_the_style_the_body_and_the_script() -> None:
    start, end = SOURCE.find("<!-- FRAGMENT-START"), SOURCE.find("<!-- FRAGMENT-END -->")

    assert 0 < start < SOURCE.find("<style>") < SOURCE.find("</script>") < end


def test_every_figure_is_described_and_holds_nothing_but_shapes() -> None:
    figures = [held for tag, held in READ.elements if tag == "svg"]
    undescribed = [
        held.get("viewbox")  # the parser writes every attribute name in lower case
        for held in figures
        if held.get("role") != "img" or len(held.get("aria-label", "")) < 80
    ]

    assert len(figures) >= 5 and len(figures) == len(READ.inside_svg)
    assert not undescribed
    assert not [inside & _NOT_A_SHAPE for inside in READ.inside_svg if inside & _NOT_A_SHAPE]


def test_every_link_inside_the_page_lands_and_the_rail_lists_every_section() -> None:
    ids = READ.named("id")
    links = {held["href"][1:] for _, held in READ.elements if held.get("href", "")[:1] == "#"}
    sections = {held["id"] for tag, held in READ.elements if tag == "section" and "id" in held}
    rail = re.findall(r'<a href="#([\w-]+)">', SOURCE.split("</nav>", 1)[0])

    assert not sorted(links - ids)
    assert sorted(rail) == sorted(sections) and len(rail) >= 10


def test_the_page_is_one_complete_document_that_a_browser_or_a_pages_site_can_serve() -> None:
    """Widely usable means: double-click it from a clone, or switch on a Pages site for docs/."""
    page = PAGE.read_text(encoding="utf-8")
    for part in (
        "<!doctype html>",
        '<html lang="en">',
        '<meta charset="utf-8">',
        "<title>",
        "</html>",
    ):
        assert part in page, f"the page is no complete HTML document any more: {part} is missing"
    assert 'name="viewport"' in page, "without it a phone shows the desktop layout, shrunk"
    front = (PAGE.parent / "index.html").read_text(encoding="utf-8")
    assert 'href="walkthrough.html"' in front, (
        "the front page of a Pages site leads to the walkthrough"
    )
    assert (PAGE.parent / ".nojekyll").exists(), (
        "a Pages site must serve docs/ as the files they are"
    )
