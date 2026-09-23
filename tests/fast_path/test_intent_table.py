"""The intent table: what each stock handler requires, the table's invariants, `narrow` biting.

The table is data: a row that loses its feature bit runs every line of code exactly as before, so
coverage cannot see it, and policy cannot either. What each row PLANS is pinned where a person
would notice, from a sentence to the service Home Assistant is asked for
(`test_sentences_reach_the_house.py`). What each stock handler REQUIRES is written out a second
time here, in Home Assistant's own numbers; changing a row means changing it here too, on purpose.

`narrow` must drop whatever the real handler would not act on, and must fail closed on anything
it cannot place: a state nobody has seen, and a state string outside the vocabulary of the
entity's domain.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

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
MEDIA = frozenset({"media_player"})

HANDLER_REQUIRES: dict[str, tuple[int, str | None]] = {
    "HassClimateSetTemperature": (1, None),
    "HassSetVolume": (4, "playing"),
    "HassMediaPause": (1, "playing"),
    "HassMediaUnpause": (16384, "paused"),
    "HassMediaNext": (32, "playing"),
    "HassMediaPrevious": (16, "playing"),
    "HassSetPosition": (4, None),
    "HassVacuumStart": (8192, None),
    "HassVacuumReturnToBase": (16, None),
}
"""The feature bit and the ONE state each stock handler requires; a row not listed requires none."""

WITH_A_STATE = sorted(intent for intent, (_, state) in HANDLER_REQUIRES.items() if state)
NEVER_REQUIRED = ("unavailable", "sleeping", "PLAYING", "playing ", "")
"""No answer, a state of an integration's own making, and near misses of the required word."""
PLAYER_STATES = [
    # Every row against the two states a handler can require, and one that none requires.
    *((intent, state) for intent in WITH_A_STATE for state in ("playing", "paused", "idle")),
    # What is outside the vocabulary is outside it whatever the row: one row stands for all.
    *(("HassMediaPause", state) for state in NEVER_REQUIRED),
]
ROW_BY_DOMAIN = sorted(
    (intent, domain) for intent, row in INTENT_TABLE.items() for domain in row.domains
)
VALUE_KINDS = {
    ActionKind.SET_BRIGHTNESS,
    ActionKind.SET_TEMPERATURE,
    ActionKind.SET_VOLUME,
    ActionKind.SET_POSITION,
}

EVERY_BIT = 0xFFFFFF
ONE_OF_EACH_DOMAIN = {
    "light": Elm.kitchen_ceiling,
    "scene": EntityId("scene.kitchen_cooking"),
    "climate": Elm.lounge_thermostat,
    "media_player": Elm.kitchen_speaker,
    "cover": Elm.lounge_blind,
    "vacuum": EntityId("vacuum.downstairs"),
}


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


@pytest.mark.parametrize(("intent", "domain"), ROW_BY_DOMAIN)
def test_a_candidate_needs_exactly_the_feature_its_handler_requires(
    intent: str, domain: str
) -> None:
    entity_id = ONE_OF_EACH_DOMAIN[domain]
    bit, state = HANDLER_REQUIRES.get(intent, (0, None))

    with_only_that_bit = _house_with(entity_id, bit, state)
    with_every_other_bit = _house_with(entity_id, EVERY_BIT & ~bit, state)

    assert _kept(intent, entity_id, with_only_that_bit) == [entity_id], (
        "a plain lamp or blind has no feature bit at all, and is still switched and opened"
    )
    assert _kept(intent, entity_id, with_every_other_bit) == ([] if bit else [entity_id])


@pytest.mark.parametrize(("intent", "state"), PLAYER_STATES)
def test_a_player_is_kept_only_in_the_state_its_handler_requires(intent: str, state: str) -> None:
    snapshot = _house_with(Elm.kitchen_speaker, EVERY_BIT, state)

    kept = _kept(intent, Elm.kitchen_speaker, snapshot)

    assert kept == ([Elm.kitchen_speaker] if state == HANDLER_REQUIRES[intent][1] else []), (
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
