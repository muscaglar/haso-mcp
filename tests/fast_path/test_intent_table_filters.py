"""Every feature and state filter of the intent table, shown to bite: remove one and this goes red.

A handler REQUIRES a feature and, for a media player, a state. `narrow` must drop whatever the
real handler would not act on, and must fail closed on anything it cannot place: a state nobody
has seen, and a state string outside the vocabulary of the entity's domain.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.ids import EntityId
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.fast_path.intent_table import INTENT_TABLE, IntentRow, narrow
from haso_house.testing.builders import make_state
from haso_house.testing.elm_cottage import Elm, elm_snapshot
from haso_house.testing.fake_clock import FakeClock

EVERY_BIT = 0xFFFFFF
REPORTED_STATES = (
    "off", "on", "idle", "playing", "paused", "standby", "buffering", "unavailable", "unknown",
)  # fmt: skip
REQUIRED_STATE = {
    "HassSetVolume": "playing",
    "HassMediaPause": "playing",
    "HassMediaUnpause": "paused",
    "HassMediaNext": "playing",
    "HassMediaPrevious": "playing",
}
REQUIRED_FEATURE = {
    "HassClimateSetTemperature": (Elm.lounge_thermostat, 1),
    "HassSetVolume": (Elm.kitchen_speaker, 4),
    "HassMediaPause": (Elm.kitchen_speaker, 1),
    "HassMediaUnpause": (Elm.kitchen_speaker, 16384),
    "HassMediaNext": (Elm.kitchen_speaker, 32),
    "HassMediaPrevious": (Elm.kitchen_speaker, 16),
    "HassSetPosition": (Elm.lounge_blind, 4),
    "HassVacuumStart": (EntityId("vacuum.downstairs"), 8192),
    "HassVacuumReturnToBase": (EntityId("vacuum.downstairs"), 16),
}


def _house_with(entity_id: EntityId, features: int, state: str | None) -> HouseSnapshot:
    """Elm Cottage with one entity given a feature mask and, for a media row, a state."""
    snapshot = elm_snapshot(FakeClock())
    entity = replace(snapshot.entities[entity_id], supported_features=features)
    changed = replace(snapshot, entities={**snapshot.entities, entity_id: entity})
    return changed if state is None else changed.with_state(make_state(entity_id, state))


def _kept(intent: str, entity_id: EntityId, snapshot: HouseSnapshot) -> list[str]:
    kept = narrow(INTENT_TABLE[intent], [snapshot.entities[entity_id]], snapshot)
    return [entity.entity_id for entity in kept]


def test_these_are_all_the_rows_that_require_a_feature_or_a_state() -> None:
    with_feature = {name for name, row in INTENT_TABLE.items() if row.required_features}
    with_state = {name for name, row in INTENT_TABLE.items() if row.skip_states}
    media = {name for name, row in INTENT_TABLE.items() if "media_player" in row.domains}

    assert with_feature == set(REQUIRED_FEATURE)
    assert with_state == set(REQUIRED_STATE) == media, "every media handler requires a state"


@pytest.mark.parametrize("intent", sorted(REQUIRED_FEATURE))
def test_a_candidate_needs_exactly_the_feature_its_handler_requires(intent: str) -> None:
    entity_id, bit = REQUIRED_FEATURE[intent]
    state = REQUIRED_STATE.get(intent)

    with_only_that_bit = _house_with(entity_id, bit, state)
    with_every_other_bit = _house_with(entity_id, EVERY_BIT & ~bit, state)

    assert _kept(intent, entity_id, with_only_that_bit) == [entity_id]
    assert _kept(intent, entity_id, with_every_other_bit) == []


@pytest.mark.parametrize("state", REPORTED_STATES)
@pytest.mark.parametrize("intent", sorted(REQUIRED_STATE))
def test_a_player_is_kept_only_in_the_state_its_handler_requires(intent: str, state: str) -> None:
    snapshot = _house_with(Elm.kitchen_speaker, EVERY_BIT, state)

    kept = _kept(intent, Elm.kitchen_speaker, snapshot)

    assert kept == ([Elm.kitchen_speaker] if state == REQUIRED_STATE[intent] else [])


@pytest.mark.parametrize("state", ["sleeping", "stopped", "PLAYING", "playing ", ""])
@pytest.mark.parametrize("intent", sorted(REQUIRED_STATE))
def test_a_state_no_media_player_is_known_to_report_is_never_the_required_one(
    intent: str, state: str
) -> None:
    snapshot = _house_with(Elm.kitchen_speaker, EVERY_BIT, state)

    assert _kept(intent, Elm.kitchen_speaker, snapshot) == [], "the real handler requires a state"


def test_a_state_filter_on_a_domain_without_a_vocabulary_keeps_nothing() -> None:
    snapshot = elm_snapshot(FakeClock()).with_state(make_state(Elm.kitchen_ceiling, "on"))
    lit = [snapshot.entities[Elm.kitchen_ceiling]]
    only_while_lit = IntentRow(
        "HassTurnOff", ActionKind.TURN_OFF, frozenset({"light"}), skip_states=frozenset({"off"})
    )

    assert narrow(only_while_lit, lit, snapshot) == (), "which states are required is unknown"
    assert narrow(INTENT_TABLE["HassTurnOff"], lit, snapshot) == tuple(lit)
