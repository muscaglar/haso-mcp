"""What people said, behind the real server: `operator:read` alone is never handed it.

The words are recorded by REAL calls (a sentence, a dictated note, a notes search), and every
tool of the operator mount is then asked with each of two keys.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import AuditKind, ClientsDocument, Recognition, RecognitionSource
from haso_house.ports import LogEvent
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    Elm,
    FakeHouse,
    client_entry,
    clients_document,
    elm_clients,
    operator_client,
)
from tests.e2e.harness import OPERATOR, Cottage, open_cottage, turn

HOUSEHOLD = "/household/mcp"
OWNER_KEY = "elm-owner-laptop-test-key"
"""The key of a second operator, who also holds `operator:transcripts`."""

DOOR_CODE = "0123456789abcdef" * 2  # token-shaped, and built here so that no literal looks like one
SENTENCE = "switch the big kitchen light on would you"
DICTATED = f"the plumber comes on tuesday, the side door code is {DOOR_CODE}"
SEARCHED = "plumber comes"
SAID = (SENTENCE, DICTATED, SEARCHED)

OPERATOR_CALLS: dict[str, dict[str, Any]] = {
    "registry_list": {"kind": "clients"},
    "entity_get": {"entity_id": str(Elm.kitchen_ceiling)},
    "history": {"entity_ids": [str(Elm.kitchen_ceiling)]},
    "logbook": {"entity_ids": [str(Elm.kitchen_ceiling)]},
    "system_log": {},
    "audit_tail": {"limit": 200},
    "policy_explain": {"client": "kitchen-node", "utterance": SENTENCE},
}
"""One ordinary call of EVERY operator tool; the first test fails when the mount gains another."""


def _teach_the_sentence(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence(SENTENCE, heard)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _clients(*, transcripts: bool, serial: int) -> ClientsDocument:
    """Elm Cottage's clients plus the owner's laptop, with or without the second scope."""
    owner = client_entry(operator_client("owner-laptop", transcripts=transcripts), OWNER_KEY)
    return clients_document(*elm_clients().entries, owner, serial=serial)


@pytest.fixture
async def cottage(tmp_path: Path) -> AsyncGenerator[Cottage]:
    """Elm Cottage with a notes folder and a second operator, after a talkative evening."""
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    household = tmp_path / "household.yaml"
    household.write_text(f"notes:\n  directory: {notes}\n")
    clients = _clients(transcripts=True, serial=4)
    async with open_cottage(_teach_the_sentence, clients, household_file=household) as cottage:
        node = KITCHEN_NODE_KEY
        sentence = {"text": SENTENCE, "idempotency_key": "turn-1"}
        answers = [
            await cottage.call(node, "handle_utterance", sentence),
            await cottage.call(
                node, "notes_append", {"text": DICTATED}, claims=turn("s2"), mount=HOUSEHOLD
            ),
            await cottage.call(
                node, "notes_search", {"query": SEARCHED}, claims=turn("s3"), mount=HOUSEHOLD
            ),
        ]
        assert [answer.outcome for answer in answers] == [("ok", None)] * 3
        recorded = {r.text for r in cottage.records(AuditKind.TOOL_CALL) if r.text is not None}
        assert recorded == set(SAID), "the trail holds the words: the question is who reads them"
        yield cottage


async def test_a_key_with_operator_read_alone_is_handed_digests_and_never_the_words(
    cottage: Cottage,
) -> None:
    listed = await cottage.rpc(LAPTOP_KEY, "tools/list", {}, mount=OPERATOR)
    assert {tool["name"] for tool in listed.result["tools"]} == set(OPERATOR_CALLS)

    answers = {
        tool: await cottage.call(LAPTOP_KEY, tool, arguments, mount=OPERATOR)
        for tool, arguments in OPERATOR_CALLS.items()
    }

    assert {tool: answer.outcome for tool, answer in answers.items()} == dict.fromkeys(
        OPERATOR_CALLS, ("ok", None)
    )
    leaked = {
        (t, said) for t, answer in answers.items() for said in SAID if said in str(answer.body)
    }
    assert not leaked
    rows = answers["audit_tail"].detail["rows"]
    told = [row for row in rows if "text_digest" in row]
    assert {row["text_digest"] for row in told} == {_digest(said) for said in SAID}
    assert all("text" not in row and row["text_withheld"] is True for row in told)
    assert not any("text_withheld" in row for row in rows if "text_digest" not in row)
    read = cottage.telemetry.events_named(LogEvent.OPERATOR_READ)
    assert [event.fields["transcripts"] for event in read] == [False] * len(OPERATOR_CALLS)


async def test_a_key_that_also_holds_the_transcripts_scope_reads_them_until_it_is_taken_away(
    cottage: Cottage,
) -> None:
    tail = await cottage.call(OWNER_KEY, "audit_tail", {"limit": 200}, mount=OPERATOR)

    texts = {row["text"] for row in tail.detail["rows"] if "text" in row}
    assert texts == {SENTENCE, DICTATED.replace(DOOR_CODE, "[redacted]"), SEARCHED}
    assert tail.detail["untrusted"] is True
    assert DOOR_CODE not in str(tail.body), "masked, as it always was"
    assert not any("text_withheld" in row for row in tail.detail["rows"])
    (read,) = cottage.telemetry.events_named(LogEvent.OPERATOR_READ)
    assert read.fields["transcripts"] is True

    # The scope is lent for an investigation: deleting it from clients.yaml ends it in seconds.
    await cottage.edit_clients(_clients(transcripts=False, serial=5))
    after = await cottage.call(OWNER_KEY, "audit_tail", {"limit": 200}, mount=OPERATOR)

    assert after.outcome == ("ok", None)
    assert not any("text" in row for row in after.detail["rows"])
