"""One posture, stated once: where a request may come from, and what the server turns away.

Several documents tell an owner or a reviewer who may reach the house through this server. A reader
who finds two answers believes the more comfortable one. So two sentences stand word for word in the
five documents that explain the posture, no file keeps a promise that was dropped, and what the
sentences promise is asked of the code: the settings, the listener and the gate.
"""

from __future__ import annotations

import html
import re
import subprocess
from dataclasses import fields
from functools import cache
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.applications import Starlette

from haso_house.domain import TurnClaims
from haso_mcp.asgi import NonLoopbackBindError, uvicorn_config
from haso_mcp.config import Settings
from haso_mcp.gate import FORBIDDEN_HEADERS, GateSettings

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
MODEL = "docs/SECURITY-MODEL.md"
ARCHITECTURE = "docs/ARCHITECTURE.md"
WALKTHROUGH = "docs/walkthrough.html"
CONTRACTS = "docs/CONTRACTS.md"

WHO_MAY_ASK = (
    "A request may come from an authorised device of a named person, through a node on the "
    "server's own machine."
)
WHAT_THE_SERVER_REFUSES = (
    "The server itself listens on loopback only, has no TLS, and refuses a request that carries "
    "a proxy's or a tunnel's header."
)
SAID_IN = ("README.md", MODEL, ARCHITECTURE, "docs/MAINTAINING.md", WALKTHROUGH)
"""The documents that explain the posture. Each holds both sentences, so none can drift alone."""

DROPPED = {
    "that a request is only ever made on the spot": r"\bin person\b",
    "that nobody can ask from elsewhere (or that the server lets them in)": r"\bremote access\b",
    "that whoever asks is at home": r"\b(?:you are|person is) at home\b",
    "that whoever asks stands beside the node": (
        r"\bto be in the room\b|\bperson in the room,? (?:to|speaks|asks)\b"
    ),
}
"""What the documents promised before a node could serve a person's own devices."""

_OPENS_A_DOOR = re.compile(r"tls|ssl|cert|proxy|proxies|forward|relay|tunnel|trust|public|remote")
"""How a setting that let the outside in would be named."""
_HEADER = re.compile(r"\b(?:cf-[a-z]|x-(?:forwarded|real|original|client))[a-z-]*\b", re.IGNORECASE)
"""A header by which a proxy or a tunnel gives itself away; `X-MCP-Header` is none."""
_COMMENT = re.compile(r"^\s*#+ ?", re.MULTILINE)
_TAG = re.compile(r"</?[a-z][^>]*>", re.IGNORECASE)
_BOLD_CELL = re.compile(r"^\| \*\*([^*]+)\*\*", re.MULTILINE)
_BOLD_OPENING = re.compile(r"^\*\*([^*]+?)\.?\*\*", re.MULTILINE)
_SPREAD = {".md", ".html", ".yaml", ".toml", ".py", ".env", ".service"}


def _read(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


@cache
def _flowed(name: str) -> str:
    """The file's words on ONE line, with no comment sign, tag or emphasis to hide a phrase."""
    text = _read(name)
    text = html.unescape(_TAG.sub("", text)) if name.endswith(".html") else text
    return " ".join(_COMMENT.sub("", text).replace("*", "").split())


def _section(name: str, opening: str) -> str:
    """The text below the `## ` heading that begins with `opening`, up to the next one."""
    parts = re.split(r"^## ", _read(name), flags=re.MULTILINE)
    return next(part for part in parts if part.startswith(opening))


def _files_with_words() -> list[str]:
    listed = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO, text=True)  # noqa: S607
    own = Path(__file__).resolve()
    named = [name for name in listed.split("\0") if Path(name).suffix in _SPREAD]
    return [name for name in named if (REPO / name).is_file() and REPO / name != own]


# ------------------------------------------------------------------ the documents, to each other


@pytest.mark.parametrize("document", SAID_IN)
def test_every_document_that_explains_the_posture_says_it_in_the_same_words(document: str) -> None:
    assert WHO_MAY_ASK in _flowed(document)
    assert WHAT_THE_SERVER_REFUSES in _flowed(document)


@pytest.mark.parametrize("promise", sorted(DROPPED))
def test_no_file_still_makes_a_promise_the_posture_has_dropped(promise: str) -> None:
    if not (REPO / ".git").exists():
        pytest.skip("a source distribution: git lists the files")
    pattern = re.compile(DROPPED[promise], re.IGNORECASE)
    named = _files_with_words()

    still = {name: found.group() for name in named if (found := pattern.search(_flowed(name)))}

    assert len(named) > 100, "git lists the tree"
    assert not still, f"these still say {promise}: say it as {MODEL} does"


def test_the_one_page_model_and_the_threat_table_name_the_same_adversaries() -> None:
    table = set(_BOLD_CELL.findall(_section(ARCHITECTURE, "12. Threat model")))
    one_page = set(_BOLD_OPENING.findall(_section(MODEL, "Who the server defends against")))

    assert table == one_page
    assert {
        *("A lost phone", "A stolen login", "A compromised Home Assistant"),
        *("A stranger's voice", "A guest key"),
    } <= table


@pytest.mark.parametrize("document", [MODEL, ARCHITECTURE])
def test_every_file_the_two_threat_models_name_is_in_the_tree(document: str) -> None:
    named = set(re.findall(r"`((?:src|tests|docs|deploy|examples)/[\w./-]*\w)`", _read(document)))

    assert named, "the pattern no longer matches how a document quotes a path"
    assert not sorted(path for path in named if not (REPO / path).exists())


# ------------------------------------------------------------------ the documents, to the code


@pytest.mark.parametrize("document", [CONTRACTS, ARCHITECTURE, MODEL, WALKTHROUGH])
def test_a_document_that_names_the_refused_headers_names_the_gates_and_no_other(
    document: str,
) -> None:
    named = {name.lower() for name in _HEADER.findall(_flowed(document))}

    assert named == set(FORBIDDEN_HEADERS)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "homeassistant.local"])  # noqa: S104
def test_loopback_only_holds_in_the_settings_and_again_at_the_listener(host: str) -> None:
    with pytest.raises(ValidationError) as refused:
        Settings.model_validate({"bind_host": host})
    assert ("bind_host",) in {error["loc"] for error in refused.value.errors()}
    with pytest.raises(NonLoopbackBindError):
        uvicorn_config(Starlette(), host=host, port=8765)


def test_the_listener_speaks_no_tls_and_believes_no_proxy() -> None:
    config = uvicorn_config(Starlette(), host="127.0.0.1", port=8765)

    assert config.is_ssl is False
    assert config.proxy_headers is False


def test_no_setting_switches_one_of_the_refusals_off() -> None:
    names = [*Settings.model_fields, *(spec.name for spec in fields(GateSettings))]

    assert not [name for name in names if _OPENS_A_DOOR.search(name)]


def test_a_turn_claim_has_no_field_for_where_it_began_or_who_spoke() -> None:
    # What tells a person's phone from a speaker is its KEY. The table of the contract is the type.
    section = _section(CONTRACTS, "2. Turn claims")
    table = section.split("| Field | Type |", 1)[1].split("\n\n", 1)[0]

    documented = re.findall(r"^\| `(\w+)` \|", table, re.MULTILINE)

    # `well_formed` is the server's own note about the claim: no client can send it.
    assert {*documented, "well_formed"} == {spec.name for spec in fields(TurnClaims)}
    assert "There is no speaker field" in section and "no field for where a turn began" in section
