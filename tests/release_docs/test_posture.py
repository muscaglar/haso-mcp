"""One posture, stated once: where a request may come from, and what the server turns away.

Several documents tell an owner or a reviewer who may reach the house through this server. A reader
who finds two answers believes the more comfortable one. So two sentences stand word for word in the
five documents that explain the posture, both threat models name the same adversaries and what each
can STILL do (played in `tests/e2e/test_devices_and_guests.py`), and what the sentences promise is
asked of the gate and the listener. A new sentence that says otherwise in new words is for a
reviewer to catch: only the old ones are known here.
"""

from __future__ import annotations

import html
import inspect
import re
from dataclasses import fields
from functools import cache
from pathlib import Path

import pytest
from starlette.applications import Starlette

from haso_house.domain import TurnClaims
from haso_house.household import HouseholdConfigError, parse_household
from haso_mcp.asgi import uvicorn_config
from haso_mcp.gate import FORBIDDEN_HEADERS, GateSettings
from tests.meta.test_repository_rules import tracked_text_files

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
MODEL = "docs/SECURITY-MODEL.md"
ARCHITECTURE = "docs/ARCHITECTURE.md"
WALKTHROUGH = "docs/walkthrough.html"
CONTRACTS = "docs/CONTRACTS.md"
MAINTAINING = "docs/MAINTAINING.md"
RUNBOOK = "docs/RUNBOOK.md"

WHO_MAY_ASK = (
    "A request may come from an authorised device of a named person, through a node on the "
    "server's own machine."
)
WHAT_THE_SERVER_REFUSES = (
    "The server itself listens on loopback only, has no TLS, and refuses a request that carries "
    "one of the three headers by which it knows a proxy or a tunnel."
)
SAID_IN = ("README.md", MODEL, ARCHITECTURE, MAINTAINING, WALKTHROUGH)
"""The documents that explain the posture. Each holds both sentences, so none can drift alone."""

STILL_OPEN = {
    "A lost phone": (
        *("Home Assistant itself", "Apple Home"),
        *("many_without_witness", "`send_to_phone`"),
    ),
    "A stolen login": ("door that authorises devices", "Mobile App", "new password"),
    "A guest key": ("`routines: none`", "`save_scene`"),
}
"""What each adversary can do all the same, as BOTH threat models have to say beside its name: a
reader who learns only what is refused issues a wider key, or acts too late."""

DROPPED = (
    "local and in person",
    "no remote access, no",
    "termination, remote access",
    "is to be in the room",
    "and you are at home",
    "person is at home",
    "a person in the room, to a node",
)
"""How the documents promised, before a node could serve a person's own devices, that whoever asks
stands in the room. The old words only: a branch that began before can bring them back."""

_HEADER = re.compile(r"\b(?:cf-[a-z]|x-(?:forwarded|real))[a-z-]*\b", re.IGNORECASE)
_LINK = re.compile(r"\]\((?:([\w./-]+\.md))?#([\w-]+)\)")
"""A link to a heading: the document (this one when left out) and the heading's anchor."""
_COMMENT = re.compile(r"^\s*#+ ?", re.MULTILINE)
_TAG = re.compile(r"</?[a-z][^>]*>", re.IGNORECASE)
_BOLD_CELL = re.compile(r"^\| \*\*([^*]+)\*\*", re.MULTILINE)
_BOLD_OPENING = re.compile(r"^\*\*([^*]+?)\.?\*\*", re.MULTILINE)
_AUDITS_THEM_ALL = re.compile(r"\bevery 401 and 403\b(?! about a key\b)", re.IGNORECASE)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _one_line(text: str) -> str:
    """The words on ONE line, with no comment sign or emphasis to hide a phrase."""
    return " ".join(_COMMENT.sub("", text).replace("*", "").split())


@cache
def _flowed(path: Path) -> str:
    text = _read(path)
    return _one_line(html.unescape(_TAG.sub("", text)) if path.suffix == ".html" else text)


def _section(name: str, opening: str, level: str = "##") -> str:
    """The text below the heading that begins with `opening`, up to the next heading."""
    parts = re.split(rf"^#{{2,{len(level)}}} ", _read(REPO / name), flags=re.MULTILINE)
    return next(part for part in parts if part.startswith(opening))


def _about(document: str, adversary: str) -> str:
    """All that a threat model says beside an adversary's name: its paragraph, or row and detail."""
    heading = "12. Threat model" if document == ARCHITECTURE else "Who the server defends against"
    blocks = re.split(r"\n(?=\*\*|\| \*\*)", _section(document, heading))
    own = [block for block in blocks if re.match(rf"(?:\| )?\*\*{adversary}\b", block)]
    assert own, f"{document} says nothing of {adversary}"
    return _one_line(" ".join(own))


# ------------------------------------------------------------------ the documents, to each other


@pytest.mark.parametrize("document", SAID_IN)
def test_every_document_that_explains_the_posture_says_it_in_the_same_words(document: str) -> None:
    assert WHO_MAY_ASK in _flowed(REPO / document)
    assert WHAT_THE_SERVER_REFUSES in _flowed(REPO / document)


def test_no_file_still_says_that_whoever_asks_is_in_the_room() -> None:
    old = re.compile("|".join(map(re.escape, DROPPED)), re.IGNORECASE)
    files = [path for path in tracked_text_files() if path != Path(__file__).resolve()]

    still = {
        str(path.relative_to(REPO)): found.group()
        for path in files
        if (found := old.search(_flowed(path)))
    }

    assert not still, f"say it as {MODEL} does"


def test_the_security_model_and_the_threat_table_name_the_same_adversaries() -> None:
    table = set(_BOLD_CELL.findall(_section(ARCHITECTURE, "12. Threat model")))
    model = set(_BOLD_OPENING.findall(_section(MODEL, "Who the server defends against")))

    assert table == model
    assert {*STILL_OPEN, "A compromised Home Assistant", "A stranger's voice"} <= table


@pytest.mark.parametrize("document", [MODEL, ARCHITECTURE])
@pytest.mark.parametrize("adversary", sorted(STILL_OPEN))
def test_both_threat_models_say_what_each_of_them_can_still_do(
    adversary: str, document: str
) -> None:
    said = _about(document, adversary)

    assert [words for words in STILL_OPEN[adversary] if words not in said] == []


@pytest.mark.parametrize(
    ("document", "heading"),
    [(MODEL, "What it does not protect"), (ARCHITECTURE, "12. Threat model")],
)
def test_both_threat_models_say_whose_token_the_server_holds_as_a_home_assistant_app(
    document: str, heading: str
) -> None:
    said = _one_line(_section(document, heading))

    assert "In `supervisor` mode" in said and "own token is an administrator's" in said


def test_the_security_model_says_which_requests_from_a_phone_are_asked_about_and_by_which_key() -> (
    None
):
    said = _one_line(_section(MODEL, "A request from somewhere else"))

    routine = "a routine without an `ask` of its own runs at once"
    assert f"{routine}, unless the phone's own entry says `confirm: routines`" in said
    assert "the household mount is asked about only for a client with `confirm: always`" in said


def test_the_steps_for_a_lost_phone_close_home_assistant_in_the_order_that_leaves_no_gap() -> None:
    # A new password ends no session, and an ended session takes no Mobile App entry with it, one
    # that a thief made included. The other way round, a phone signs in and registers again.
    steps = _section(RUNBOOK, "A phone was lost", "###")

    in_order = ("- **The password.**", "- **The sessions.**", "- **New users**")
    and_then = ("- **The app's own addresses.**", "- **Apple Home**", "suspended: true")
    places = [steps.index(each) for each in (*in_order, *and_then)]
    assert places == sorted(places)
    assert "EVERY other entry that nobody can vouch for" in _one_line(steps)


def test_the_steps_for_a_lost_phone_keep_what_the_client_could_do() -> None:
    # Suspending a client empties its lines of `reach`: without a copy the thief had nothing.
    steps = _section(RUNBOOK, "A phone was lost", "###")

    assert steps.index("cp -p /etc/haso-mcp/clients.yaml") < steps.index("suspended: true")
    assert "HASO_MCP_CLIENTS_FILE=/etc/haso-mcp/clients.before.yaml" in steps


def test_the_steps_for_a_lost_phone_raise_the_serial_to_let_the_client_back_in() -> None:
    # A client stays suspended until a HIGHER serial (`keys/memory.py`): the word alone is not all.
    steps = _one_line(_section(RUNBOOK, "A phone was lost", "###"))

    assert "Take `suspended` out" in (last := steps[steps.index("5. Take") :])
    assert "raise `serial` and reload" in last and "`keys.kept_suspended`" in last


def test_the_steps_for_a_lost_phone_never_leave_a_file_the_server_does_not_start_on() -> None:
    steps = _one_line(_section(RUNBOOK, "A phone was lost", "###"))

    with pytest.raises(HouseholdConfigError, match=r"phones\.people"):
        parse_household({"phones": {"people": []}})  # the only person listed, taken out
    assert parse_household({}).phones is None
    assert "If nobody else is listed there, take out the whole `phones` key" in steps
    assert "run `lint` before you restart" in steps


@pytest.mark.parametrize("document", [MODEL, ARCHITECTURE])
def test_every_file_the_two_threat_models_name_is_in_the_tree(document: str) -> None:
    named = re.findall(r"`((?:src|tests|docs|deploy|examples)/[\w./-]*\w)`", _read(REPO / document))

    assert named, "the pattern no longer matches how a document quotes a path"
    assert not sorted({path for path in named if not (REPO / path).exists()})


@pytest.mark.parametrize("document", ["README.md", MODEL, ARCHITECTURE])
def test_a_link_to_a_heading_finds_that_heading(document: str) -> None:
    def anchors(path: Path) -> set[str]:
        headings = re.findall(r"^#+ (.+)$", _read(path), re.MULTILINE)
        return {re.sub(r"[^\w\- ]", "", each.lower()).replace(" ", "-") for each in headings}

    own = REPO / document
    links = [(own.parent / to if to else own, at) for to, at in _LINK.findall(_read(own))]

    assert [f"{path.name}#{at}" for path, at in links if at not in anchors(path)] == []


# ------------------------------------------------------------------ the documents, to the code


@pytest.mark.parametrize("document", [CONTRACTS, ARCHITECTURE, MODEL, WALKTHROUGH])
def test_a_document_that_names_headers_names_each_of_the_three_the_gate_refuses(
    document: str,
) -> None:
    named = {name.lower() for name in _HEADER.findall(_flowed(REPO / document))}

    assert len(FORBIDDEN_HEADERS) == 3, "the shared sentence counts them"
    assert set(FORBIDDEN_HEADERS) <= named


def test_no_file_promises_an_audit_record_of_a_request_the_gate_itself_refused() -> None:
    files = [path for path in tracked_text_files() if path != Path(__file__).resolve()]

    assert [str(path) for path in files if _AUDITS_THEM_ALL.search(_flowed(path))] == []


def test_neither_the_gate_nor_the_listener_takes_a_switch_that_turns_a_refusal_off() -> None:
    # Both refusals are made where no setting reaches. A new field or parameter here is a decision
    # about the posture: say in the documents what it opens before adding it to this list.
    gate = {spec.name for spec in fields(GateSettings)}
    listener = set(inspect.signature(uvicorn_config).parameters)

    assert gate == {
        *("allowed_hosts", "max_body_bytes"),
        *("backoff_after", "backoff_base_s", "backoff_max_s"),
    }
    assert listener == {"app", "host", "port"}
    assert uvicorn_config(Starlette(), host="127.0.0.1", port=8765).is_ssl is False


def test_a_turn_claim_has_no_field_for_where_it_began_or_who_spoke() -> None:
    # What tells a person's phone from a speaker is its KEY. The table of the contract is the type.
    section = _section(CONTRACTS, "2. Turn claims")
    table = section.split("| Field | Type |", 1)[1].split("\n\n", 1)[0]

    documented = re.findall(r"^\| `(\w+)` \|", table, re.MULTILINE)

    # `well_formed` is the server's own note about the claim: no client can send it.
    assert {*documented, "well_formed"} == {spec.name for spec in fields(TurnClaims)}
    assert "There is no speaker field" in section and "no field for where a turn began" in section
