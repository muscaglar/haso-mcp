"""The intent table repeats the stock handlers' filters, and `narrow` applies them to a snapshot."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from typing import Any, cast

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.ids import EntityId
from haso_house.domain.never import NEVER_SERVICE_DOMAINS
from haso_house.domain.services import HouseService
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.fast_path.intent_table import INTENT_TABLE, PERCENT, IntentRow, narrow
from haso_house.testing.builders import make_entity, make_state
from haso_house.testing.elm_cottage import Elm, elm_snapshot
from haso_house.testing.fake_clock import FakeClock

STUDY_HATCH = EntityId("cover.study_hatch")
LOUNGE_TV = EntityId("media_player.lounge_tv")
VALUE_KINDS = {
    ActionKind.SET_BRIGHTNESS,
    ActionKind.SET_TEMPERATURE,
    ActionKind.SET_VOLUME,
    ActionKind.SET_POSITION,
}


def _snapshot() -> HouseSnapshot:
    return elm_snapshot(FakeClock())


def _ids(entities: tuple[Any, ...]) -> list[str]:
    return [entity.entity_id for entity in entities]


def test_the_table_is_keyed_by_intent_name_and_cannot_be_edited() -> None:
    assert all(name == row.intent for name, row in INTENT_TABLE.items())
    with pytest.raises(TypeError):
        cast("dict[str, IntentRow]", INTENT_TABLE)["HassUnlock"] = INTENT_TABLE["HassTurnOn"]
    row = cast("Any", INTENT_TABLE["HassTurnOn"])
    with pytest.raises(FrozenInstanceError):
        row.kind = ActionKind.OPEN


def test_no_row_can_ever_lead_to_a_script_or_to_a_never_service_domain() -> None:
    actuatable = {service.domain for service in HouseService} - {"script"}

    for row in INTENT_TABLE.values():
        assert row.domains, row.intent
        assert row.domains <= actuatable, row.intent
        assert not row.domains & NEVER_SERVICE_DOMAINS, row.intent
        assert "script" not in row.domains, "a script runs only as a declared routine"


def test_timers_questions_and_small_talk_have_no_row() -> None:
    for intent in ("HassStartTimer", "HassCancelTimer", "HassGetState", "HassNevermind"):
        assert intent not in INTENT_TABLE


def test_a_row_has_a_value_slot_exactly_when_its_action_needs_a_value() -> None:
    for row in INTENT_TABLE.values():
        assert (row.value_slot is not None) == (row.kind in VALUE_KINDS), row.intent
        assert row.unit is None or row.value_slot is not None, row.intent


def test_percentages_say_so_and_a_temperature_leaves_the_unit_to_the_house() -> None:
    assert INTENT_TABLE["HassLightSet"].unit == PERCENT
    assert INTENT_TABLE["HassSetVolume"].unit == PERCENT
    assert INTENT_TABLE["HassSetPosition"].unit == PERCENT
    assert INTENT_TABLE["HassClimateSetTemperature"].unit is None


def test_a_cover_without_the_set_position_feature_is_dropped_for_a_position_sentence() -> None:
    snapshot = _snapshot()
    covers = [snapshot.entities[Elm.lounge_blind], snapshot.entities[STUDY_HATCH]]

    kept = narrow(INTENT_TABLE["HassSetPosition"], covers, snapshot)

    assert _ids(kept) == [Elm.lounge_blind]
    assert _ids(narrow(INTENT_TABLE["HassOpenCover"], covers, snapshot)) == [
        Elm.lounge_blind,
        STUDY_HATCH,
    ], "opening needs no feature, so the same hatch survives an open sentence"


def test_a_domain_the_intent_does_not_handle_is_dropped() -> None:
    snapshot = _snapshot()
    mixed = [
        snapshot.entities[Elm.server_rack],
        snapshot.entities[Elm.kitchen_ceiling],
        snapshot.entities[Elm.goodnight],
        snapshot.entities[Elm.front_door],
    ]

    assert _ids(narrow(INTENT_TABLE["HassTurnOn"], mixed, snapshot)) == [Elm.kitchen_ceiling]
    assert _ids(narrow(INTENT_TABLE["HassTurnOff"], mixed, snapshot)) == [Elm.kitchen_ceiling]


def test_a_scene_can_be_turned_on_but_not_off() -> None:
    snapshot = _snapshot()
    scene = [snapshot.entities[EntityId("scene.kitchen_cooking")]]

    assert narrow(INTENT_TABLE["HassTurnOn"], scene, snapshot) == tuple(scene)
    assert narrow(INTENT_TABLE["HassTurnOff"], scene, snapshot) == ()


def test_a_player_is_paused_only_while_it_is_playing() -> None:
    idle = _snapshot()
    speaker = [idle.entities[Elm.kitchen_speaker]]
    playing = idle.with_state(make_state(Elm.kitchen_speaker, "playing"))
    paused = idle.with_state(make_state(Elm.kitchen_speaker, "paused"))

    assert narrow(INTENT_TABLE["HassMediaPause"], speaker, idle) == ()
    assert narrow(INTENT_TABLE["HassMediaPause"], speaker, playing) == tuple(speaker)
    assert narrow(INTENT_TABLE["HassMediaUnpause"], speaker, playing) == ()
    assert narrow(INTENT_TABLE["HassMediaUnpause"], speaker, paused) == tuple(speaker)
    assert narrow(INTENT_TABLE["HassSetVolume"], speaker, playing) == tuple(speaker)


def test_a_player_without_the_feature_is_dropped_even_while_it_plays() -> None:
    snapshot = _snapshot().with_state(make_state(LOUNGE_TV, "playing"))
    television = [snapshot.entities[LOUNGE_TV]]

    assert narrow(INTENT_TABLE["HassMediaPause"], television, snapshot) == ()
    assert narrow(INTENT_TABLE["HassMediaNext"], television, snapshot) == ()


def test_a_required_state_nobody_has_seen_cannot_be_shown_to_hold() -> None:
    full = _snapshot()
    stateless = replace(
        full, states={k: v for k, v in full.states.items() if k != Elm.kitchen_speaker}
    )
    speaker = [full.entities[Elm.kitchen_speaker]]
    any_state = IntentRow("HassSetVolume", ActionKind.SET_VOLUME, frozenset({"media_player"}))

    assert narrow(INTENT_TABLE["HassSetVolume"], speaker, stateless) == ()
    assert narrow(any_state, speaker, stateless) == tuple(speaker), "no state filter, no state"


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
