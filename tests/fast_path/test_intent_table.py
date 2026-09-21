"""The intent table: every row pinned in literals, its invariants, and `narrow` shown to bite.

The table is data: a row that maps "turn off" to TURN_ON, or loses its feature bit, runs every
line of code exactly as before. Coverage cannot see that, and policy cannot either (switching a
light on is as allowed as switching it off). So each row is written out a second time here, in
literals; changing a row means changing it here too, on purpose. The numbers are Home Assistant's
feature bits for the row's domain.

A handler REQUIRES a feature and, for a media player, a state. `narrow` must drop whatever the
real handler would not act on, and must fail closed on anything it cannot place: a state nobody
has seen, and a state string outside the vocabulary of the entity's domain.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from typing import Any, cast

import pytest

from haso_house.domain import (
    NEVER_SERVICE_DOMAINS,
    ActionKind,
    EntityId,
    HouseService,
    HouseSnapshot,
)
from haso_house.fast_path import INTENT_TABLE, IntentRow, narrow
from haso_house.testing import Elm, FakeClock, elm_snapshot, make_entity, make_state
from tests.fast_path.rig import STUDY_HATCH

LIGHT = frozenset({"light"})
COVER = frozenset({"cover"})
MEDIA = frozenset({"media_player"})
VACUUM = frozenset({"vacuum"})

REPORTED_STATES = frozenset(
    {"off", "on", "idle", "playing", "paused", "standby", "buffering", "unavailable", "unknown"}
)
ANY_STATE_BUT_PLAYING = REPORTED_STATES - {"playing"}
ANY_STATE_BUT_PAUSED = REPORTED_STATES - {"paused"}

EXPECTED_ROWS = (
    IntentRow("HassTurnOn", ActionKind.TURN_ON, frozenset({"light", "scene"})),
    IntentRow("HassTurnOff", ActionKind.TURN_OFF, LIGHT),
    IntentRow("HassLightSet", ActionKind.SET_BRIGHTNESS, LIGHT, 0, frozenset(), "brightness", "%"),
    IntentRow(
        "HassClimateSetTemperature",
        ActionKind.SET_TEMPERATURE,
        frozenset({"climate"}),
        required_features=1,
        value_slot="temperature",
        unit=None,
    ),
    IntentRow(
        "HassSetVolume", ActionKind.SET_VOLUME, MEDIA, 4, ANY_STATE_BUT_PLAYING, "volume_level", "%"
    ),
    IntentRow("HassMediaPause", ActionKind.MEDIA_PAUSE, MEDIA, 1, ANY_STATE_BUT_PLAYING),
    IntentRow("HassMediaUnpause", ActionKind.MEDIA_PLAY, MEDIA, 16384, ANY_STATE_BUT_PAUSED),
    IntentRow("HassMediaNext", ActionKind.MEDIA_NEXT, MEDIA, 32, ANY_STATE_BUT_PLAYING),
    IntentRow("HassMediaPrevious", ActionKind.MEDIA_PREVIOUS, MEDIA, 16, ANY_STATE_BUT_PLAYING),
    IntentRow("HassOpenCover", ActionKind.OPEN, COVER),
    IntentRow("HassCloseCover", ActionKind.CLOSE, COVER),
    IntentRow("HassSetPosition", ActionKind.SET_POSITION, COVER, 4, frozenset(), "position", "%"),
    IntentRow("HassVacuumStart", ActionKind.START, VACUUM, 8192),
    IntentRow("HassVacuumReturnToBase", ActionKind.RETURN_TO_BASE, VACUUM, 16),
)
WITH_A_FEATURE = [row for row in EXPECTED_ROWS if row.required_features]
WITH_A_STATE = [row for row in EXPECTED_ROWS if row.skip_states]
VALUE_KINDS = {
    ActionKind.SET_BRIGHTNESS,
    ActionKind.SET_TEMPERATURE,
    ActionKind.SET_VOLUME,
    ActionKind.SET_POSITION,
}

EVERY_BIT = 0xFFFFFF
ONE_OF_EACH_DOMAIN = {
    "climate": Elm.lounge_thermostat,
    "media_player": Elm.kitchen_speaker,
    "cover": Elm.lounge_blind,
    "vacuum": EntityId("vacuum.downstairs"),
}


def _intent(row: IntentRow) -> str:
    return row.intent


def _required_state(row: IntentRow) -> str | None:
    """The one state the handler of an expected row requires; None when it requires none."""
    if not row.skip_states:
        return None
    (required,) = REPORTED_STATES - row.skip_states
    return required


def _snapshot() -> HouseSnapshot:
    return elm_snapshot(FakeClock())


def _house_with(entity_id: EntityId, features: int, state: str | None) -> HouseSnapshot:
    """Elm Cottage with one entity given a feature mask and, for a media row, a state."""
    snapshot = _snapshot()
    entity = replace(snapshot.entities[entity_id], supported_features=features)
    changed = replace(snapshot, entities={**snapshot.entities, entity_id: entity})
    return changed if state is None else changed.with_state(make_state(entity_id, state))


def _kept(intent: str, entity_id: EntityId, snapshot: HouseSnapshot) -> list[str]:
    return _ids(narrow(INTENT_TABLE[intent], [snapshot.entities[entity_id]], snapshot))


def _ids(entities: tuple[Any, ...]) -> list[str]:
    return [entity.entity_id for entity in entities]


# ---------------------------------------------------------------- the rows


def test_the_table_holds_exactly_these_rows_and_no_other() -> None:
    expected = {row.intent: row for row in EXPECTED_ROWS}

    assert len(expected) == len(EXPECTED_ROWS), "an intent is written out twice above"
    assert dict(INTENT_TABLE) == expected, "timers, questions and small talk have no row"


def test_the_table_and_its_rows_cannot_be_edited() -> None:
    with pytest.raises(TypeError):
        cast("dict[str, IntentRow]", INTENT_TABLE)["HassUnlock"] = INTENT_TABLE["HassTurnOn"]
    row = cast("Any", INTENT_TABLE["HassTurnOn"])
    with pytest.raises(FrozenInstanceError):
        row.kind = ActionKind.OPEN


def test_no_row_can_ever_lead_to_a_script_or_to_a_never_service_domain() -> None:
    actuatable = {service.domain for service in HouseService} - {"script"}

    for row in INTENT_TABLE.values():
        assert row.domains, row.intent
        assert row.domains <= actuatable, "a script runs only as a declared routine"
        assert not row.domains & NEVER_SERVICE_DOMAINS, row.intent


def test_a_row_has_a_value_slot_exactly_when_its_action_needs_a_value() -> None:
    for row in INTENT_TABLE.values():
        assert (row.value_slot is not None) == (row.kind in VALUE_KINDS), row.intent
        assert row.unit is None or row.value_slot is not None, row.intent


# ---------------------------------------------------------------- narrow: features and states


@pytest.mark.parametrize("row", WITH_A_FEATURE, ids=_intent)
def test_a_candidate_needs_exactly_the_feature_its_handler_requires(row: IntentRow) -> None:
    (domain,) = row.domains
    entity_id, bit, state = ONE_OF_EACH_DOMAIN[domain], row.required_features, _required_state(row)

    with_only_that_bit = _house_with(entity_id, bit, state)
    with_every_other_bit = _house_with(entity_id, EVERY_BIT & ~bit, state)

    assert _kept(row.intent, entity_id, with_only_that_bit) == [entity_id]
    assert _kept(row.intent, entity_id, with_every_other_bit) == []


@pytest.mark.parametrize("state", [*sorted(REPORTED_STATES), "sleeping", "PLAYING", "playing ", ""])
@pytest.mark.parametrize("row", WITH_A_STATE, ids=_intent)
def test_a_player_is_kept_only_in_the_state_its_handler_requires(
    row: IntentRow, state: str
) -> None:
    snapshot = _house_with(Elm.kitchen_speaker, EVERY_BIT, state)

    kept = _kept(row.intent, Elm.kitchen_speaker, snapshot)

    assert kept == ([Elm.kitchen_speaker] if state == _required_state(row) else []), (
        "a state no media player is known to report is never the required one"
    )


def test_a_state_filter_on_a_domain_without_a_vocabulary_keeps_nothing() -> None:
    snapshot = _snapshot().with_state(make_state(Elm.kitchen_ceiling, "on"))
    lit = [snapshot.entities[Elm.kitchen_ceiling]]
    only_while_lit = IntentRow(
        "HassTurnOff", ActionKind.TURN_OFF, LIGHT, skip_states=frozenset({"off"})
    )

    assert narrow(only_while_lit, lit, snapshot) == (), "which states are required is unknown"
    assert narrow(INTENT_TABLE["HassTurnOff"], lit, snapshot) == tuple(lit)


def test_a_required_state_nobody_has_seen_cannot_be_shown_to_hold() -> None:
    full = _snapshot()
    stateless = replace(
        full, states={k: v for k, v in full.states.items() if k != Elm.kitchen_speaker}
    )
    speaker = [full.entities[Elm.kitchen_speaker]]
    any_state = IntentRow("HassSetVolume", ActionKind.SET_VOLUME, MEDIA)

    assert narrow(INTENT_TABLE["HassSetVolume"], speaker, stateless) == ()
    assert narrow(any_state, speaker, stateless) == tuple(speaker), "no state filter, no state"


# ---------------------------------------------------------------- narrow: domains and the snapshot


def test_a_domain_the_intent_does_not_handle_is_dropped() -> None:
    snapshot = _snapshot()
    cooking = EntityId("scene.kitchen_cooking")
    mixed = [
        snapshot.entities[entity_id]
        for entity_id in (
            Elm.server_rack,
            Elm.kitchen_ceiling,
            Elm.goodnight,
            cooking,
            Elm.front_door,
        )
    ]

    assert _ids(narrow(INTENT_TABLE["HassTurnOn"], mixed, snapshot)) == [
        Elm.kitchen_ceiling,
        cooking,
    ]
    assert _ids(narrow(INTENT_TABLE["HassTurnOff"], mixed, snapshot)) == [Elm.kitchen_ceiling], (
        "a scene can be turned on but not off"
    )


def test_every_surviving_entity_is_the_snapshots_own_record() -> None:
    snapshot = _snapshot()
    stranger = make_entity("light.not_in_the_mirror", area="kitchen")
    stale = replace(snapshot.entities[STUDY_HATCH], supported_features=4)
    row = INTENT_TABLE["HassSetPosition"]

    assert narrow(INTENT_TABLE["HassTurnOn"], [stranger], snapshot) == ()
    assert narrow(row, [stale], snapshot) == (), "features are read from the snapshot, not the copy"
    kept = narrow(row, [replace(snapshot.entities[Elm.lounge_blind], name="Stale")], snapshot)
    assert kept == (snapshot.entities[Elm.lounge_blind],)


def test_order_is_kept_and_a_repeated_candidate_appears_once() -> None:
    snapshot = _snapshot()
    lamp, ceiling = snapshot.entities[Elm.lounge_lamp], snapshot.entities[Elm.kitchen_ceiling]

    kept = narrow(INTENT_TABLE["HassTurnOn"], [lamp, ceiling, lamp], snapshot)

    assert kept == (lamp, ceiling)
