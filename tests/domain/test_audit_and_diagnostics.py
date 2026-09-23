from __future__ import annotations

import json
import re
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

import pytest

from haso_house.domain import (
    OCCUPANCY_DOMAINS,
    ActionKind,
    AuditEvent,
    AuditKind,
    AuditRecord,
    ChallengeId,
    ClientId,
    ClientKind,
    DecisionId,
    DecisionOutcome,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    EvidenceKind,
    ExplainedAction,
    ExplainRequest,
    HistoryRequest,
    InvalidValueError,
    JsonValue,
    Mount,
    OutboxItemId,
    OutboxPriority,
    PolicyHash,
    ReasonCode,
    RequestId,
    SessionId,
    TargetSelector,
    Tier,
    audit_text,
)

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
FULL = AuditRecord(
    at=NOW,
    kind=AuditKind.CHALLENGE,
    event=AuditEvent.CONSUMED,
    count=3,
    request_id=RequestId("request-1"),
    client_id=ClientId("kitchen-node"),
    target_client_id=ClientId("lounge-node"),
    client_kind=ClientKind.VOICE,
    session_id=SessionId("kitchen-s1"),
    tool=EntryPoint.ACT,
    mount=Mount.VOICE,
    status=EnvelopeStatus.PARTIAL,
    reason=ReasonCode.SOME_CALLS_FAILED,
    duration_ms=412,
    decision_id=DecisionId("decision-1"),
    undo_of=DecisionId("decision-0"),
    dry_run=False,
    replayed=True,
    outcome=DecisionOutcome.APPROVED,
    tier=Tier.WITNESS,
    entity_ids=(EntityId("cover.lounge_blind"),),
    entity_count=1,
    failed_ids=(EntityId("light.lounge_lamp"),),
    services=("cover.open_cover",),
    policy_hash=PolicyHash("hash-1"),
    serial=7,
    challenge_id=ChallengeId("challenge-1"),
    evidence_kind=EvidenceKind.ENTITY_EDGE,
    evidence_entity=EntityId("binary_sensor.kitchen_confirm_button"),
    item_id=OutboxItemId("item-1"),
    priority=OutboxPriority.HIGH,
    tainted=False,
    wake_word=True,
    text="open the lounge blind",
    text_digest="0" * 64,
)


def test_a_record_on_the_wire_omits_everything_that_is_unset() -> None:
    wire = AuditRecord(at=NOW, kind=AuditKind.AUTH, event=AuditEvent.UNKNOWN_KEY).to_wire()

    assert wire == {"at": "2026-03-02T08:00:00+00:00", "kind": "auth", "event": "unknown_key"}


def test_a_full_record_survives_the_wire() -> None:
    wire = FULL.to_wire()

    unset = [spec.name for spec in fields(FULL) if getattr(FULL, spec.name) in (None, ())]
    assert not unset, "give FULL a value for the new field, so its way back is tested too"
    assert wire["entity_ids"] == ["cover.lounge_blind"]
    assert (wire["tainted"], wire["dry_run"], wire["duration_ms"]) == (False, False, 412)
    assert AuditRecord.from_wire(json.loads(json.dumps(wire))) == FULL, "as a line of the log"


def test_an_older_build_can_read_a_log_with_fields_it_does_not_know() -> None:
    assert AuditRecord.from_wire({**FULL.to_wire(), "added_in_contract_2": "x"}) == FULL


_MALFORMED: list[dict[str, JsonValue]] = [
    {"at": None}, {"at": "yesterday"}, {"kind": "gossip"}, {"serial": "7"}, {"serial": True},
    {"tainted": "no"}, {"entity_ids": "cover.lounge_blind"}, {"entity_ids": [1]}, {"client_id": 5},
    # A time with no offset compares with none: a reader sorting the trail would crash on it.
    {"at": "2026-03-02T08:00:00"},
]  # fmt: skip
_NOT_RECORDS: list[dict[str, JsonValue]] = [{"kind": "auth"}, {}]


@pytest.mark.parametrize(
    "line", [*({**FULL.to_wire(), **change} for change in _MALFORMED), *_NOT_RECORDS]
)
def test_a_malformed_line_is_an_invalid_value(line: dict[str, JsonValue]) -> None:
    with pytest.raises(InvalidValueError):
        AuditRecord.from_wire(line)


def test_the_documented_audit_kinds_and_event_words_are_exactly_the_ones_in_the_code() -> None:
    """Whoever reads the trail filters on these strings: docs/CONTRACTS.md section 9 pins them."""
    contracts = Path(__file__).resolve().parents[2] / "docs" / "CONTRACTS.md"
    section = contracts.read_text(encoding="utf-8").split("\n## 9. The audit record", 1)[1]
    table = section.split("| `kind` | `event` | Written by |", 1)[1].split("\n\n", 1)[0]
    documented: dict[str, set[str]] = {}
    for line in table.splitlines()[2:]:
        kind, events, _ = (cell.strip() for cell in line.strip().strip("|").split("|", 2))
        words = re.findall(r"`([^`]+)`", re.sub(r"\([^)]*\)", "", events))  # not the reasons
        documented[kind.strip("`")] = set(words)

    assert set(documented) == {kind.value for kind in AuditKind}
    assert set().union(*documented.values()) == {event.value for event in AuditEvent}
    assert documented["challenge"] == {"minted", "consumed", "declined", "refused"}


def test_what_a_person_said_is_kept_only_when_the_server_acted_on_it_or_refused_it() -> None:
    kept, digest = audit_text("open the garage", EnvelopeStatus.REFUSED)
    dropped, same_digest = audit_text("open the garage", EnvelopeStatus.MISS)

    assert kept == "open the garage"
    assert dropped is None
    assert digest == same_digest
    assert len(digest) == 64
    assert audit_text("lights on", EnvelopeStatus.OK)[0] == "lights on"


def _history_is_served(entity_id: str) -> bool:
    try:
        HistoryRequest((EntityId("light.kitchen_ceiling"), EntityId(entity_id)))
    except InvalidValueError:
        return False
    return True


def test_a_week_of_who_was_home_is_not_served_even_to_an_operator() -> None:
    assert {"person", "device_tracker", "zone", "alarm_control_panel"} == OCCUPANCY_DOMAINS
    # One comparison of the whole list, so a failure names every domain that got through.
    served = [d for d in sorted(OCCUPANCY_DOMAINS) if _history_is_served(f"{d}.resident")]
    assert served == []
    assert _history_is_served("sensor.kitchen_temperature")


@pytest.mark.parametrize("utterance", ["", "   ", "x" * 501], ids=repr)
def test_policy_explain_refuses_a_sentence_nobody_could_have_said(utterance: str) -> None:
    with pytest.raises(InvalidValueError):
        ExplainRequest(ClientId("kitchen-node"), utterance=utterance)
    assert ExplainRequest(ClientId("kitchen-node"), utterance="x" * 500).utterance


def test_policy_explain_takes_exactly_one_of_utterance_and_action() -> None:
    laptop = ClientId("kitchen-node")
    action = ExplainedAction(ActionKind.OPEN, TargetSelector(name="garage"))

    with pytest.raises(InvalidValueError):
        ExplainRequest(laptop)
    with pytest.raises(InvalidValueError):
        ExplainRequest(laptop, utterance="open the garage", action=action)
    assert ExplainRequest(laptop, action=action).utterance is None
    assert ExplainRequest(laptop, utterance="open the garage").language == "en-GB"
