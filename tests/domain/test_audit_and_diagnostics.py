from __future__ import annotations

from datetime import UTC, datetime

import pytest

from haso_house.domain import (
    ATTRIBUTE_ALLOW_LIST,
    OCCUPANCY_DOMAINS,
    THIRD_PARTY_ATTRIBUTES,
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
    ListingKind,
    ListingRequest,
    PolicyHash,
    ReasonCode,
    RequestId,
    TailRequest,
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
    tool=EntryPoint.ACT,
    status=EnvelopeStatus.PARTIAL,
    reason=ReasonCode.SOME_CALLS_FAILED,
    decision_id=DecisionId("decision-1"),
    outcome=DecisionOutcome.APPROVED,
    tier=Tier.WITNESS,
    entity_ids=(EntityId("cover.lounge_blind"),),
    failed_ids=(EntityId("light.lounge_lamp"),),
    services=("cover.open_cover",),
    policy_hash=PolicyHash("hash-1"),
    serial=7,
    challenge_id=ChallengeId("challenge-1"),
    evidence_kind=EvidenceKind.ENTITY_EDGE,
    evidence_entity=EntityId("binary_sensor.kitchen_confirm_button"),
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

    assert wire["entity_ids"] == ["cover.lounge_blind"]
    assert wire["tainted"] is False
    assert AuditRecord.from_wire(wire) == FULL


def test_an_older_build_can_read_a_log_with_fields_it_does_not_know() -> None:
    assert AuditRecord.from_wire({**FULL.to_wire(), "added_in_contract_2": "x"}) == FULL


@pytest.mark.parametrize(
    "change",
    [{"at": None}, {"at": "yesterday"}, {"kind": "gossip"}, {"tier": "maybe"}, {"serial": "7"},
     {"serial": True}, {"tainted": "no"}, {"entity_ids": "cover.lounge_blind"},
     {"entity_ids": [1]}, {"client_id": 5}, {"event": "made_up"}, {"count": "3"}],
)  # fmt: skip
def test_a_malformed_line_is_an_invalid_value(change: dict[str, JsonValue]) -> None:
    with pytest.raises(InvalidValueError):
        AuditRecord.from_wire({**FULL.to_wire(), **change})


def test_a_line_without_time_and_kind_is_not_a_record() -> None:
    with pytest.raises(InvalidValueError):
        AuditRecord.from_wire({"event": "minted"})


def test_every_writer_spells_an_audit_event_the_same_way() -> None:
    assert {event.value for event in AuditEvent} == {
        "minted", "consumed", "declined", "refused", "queued", "acked", "missing_key",
        "unknown_key", "expired_key", "suspended", "wrong_mount", "clients_loaded",
        "policy_loaded",
    }  # fmt: skip


def test_no_audit_field_could_hold_key_material_or_state_attributes() -> None:
    names = set(AuditRecord.__dataclass_fields__)

    assert not {n for n in names if "key" in n or "token" in n or "secret" in n or "attribute" in n}


def test_what_a_person_said_is_kept_only_when_the_server_acted_on_it_or_refused_it() -> None:
    kept, digest = audit_text("open the garage", EnvelopeStatus.REFUSED)
    dropped, same_digest = audit_text("open the garage", EnvelopeStatus.MISS)

    assert kept == "open the garage"
    assert dropped is None
    assert digest == same_digest
    assert len(digest) == 64
    assert audit_text("lights on", EnvelopeStatus.OK)[0] == "lights on"


def test_the_attribute_allow_list_has_nothing_token_shaped_in_it() -> None:
    risky = ("token", "picture", "url", "webhook", "secret", "password", "key")

    assert not {name for name in ATTRIBUTE_ALLOW_LIST if any(word in name for word in risky)}
    assert "friendly_name" in ATTRIBUTE_ALLOW_LIST
    assert THIRD_PARTY_ATTRIBUTES <= ATTRIBUTE_ALLOW_LIST
    assert {"media_title", "source"} == THIRD_PARTY_ATTRIBUTES


@pytest.mark.parametrize("limit", [0, 201])
def test_listing_and_tail_limits_are_one_to_200(limit: int) -> None:
    with pytest.raises(InvalidValueError):
        ListingRequest(ListingKind.ENTITIES, limit=limit)
    with pytest.raises(InvalidValueError):
        TailRequest(limit)


def test_the_defaults_are_modest() -> None:
    assert ListingRequest(ListingKind.AREAS).limit == 50
    assert TailRequest().limit == 50


def test_operator_history_takes_one_to_eight_entities_and_up_to_a_week() -> None:
    ids = tuple(EntityId(f"sensor.s_{number}") for number in range(9))

    with pytest.raises(InvalidValueError):
        HistoryRequest(())
    with pytest.raises(InvalidValueError):
        HistoryRequest(ids)
    with pytest.raises(InvalidValueError):
        HistoryRequest(ids[:1], period_hours=169)
    assert HistoryRequest(ids[:8]).period_hours == 24


@pytest.mark.parametrize(
    "entity_id",
    ["person.resident", "device_tracker.resident_phone", "zone.home", "alarm_control_panel.house"],
)
def test_a_week_of_who_was_home_is_not_served_even_to_an_operator(entity_id: str) -> None:
    assert {"person", "device_tracker", "zone", "alarm_control_panel"} == OCCUPANCY_DOMAINS
    with pytest.raises(InvalidValueError):
        HistoryRequest((EntityId("light.kitchen_ceiling"), EntityId(entity_id)))


@pytest.mark.parametrize("utterance", ["", "   ", "\n\t", "x" * 501], ids=repr)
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
