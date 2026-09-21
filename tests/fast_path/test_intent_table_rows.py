"""Every row of the intent table, written out a second time, so that no edit to one goes unseen.

The table is data: a row that maps "turn off" to TURN_ON, or loses its feature bit, runs every
line of code exactly as before. Coverage cannot see that, and policy cannot either (switching a
light on is as allowed as switching it off). This file can: it states, in literals, what each
intent means and which filters its stock handler applies. Changing a row means changing it here
too, on purpose. The numbers are Home Assistant's feature bits for the row's domain.
"""

from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.fast_path.intent_table import INTENT_TABLE, IntentRow

LIGHT = frozenset({"light"})
COVER = frozenset({"cover"})
MEDIA = frozenset({"media_player"})
VACUUM = frozenset({"vacuum"})

_NOT_ANSWERING = {"unavailable", "unknown"}
ANY_STATE_BUT_PLAYING = frozenset(
    {"off", "on", "idle", "paused", "standby", "buffering"} | _NOT_ANSWERING
)
ANY_STATE_BUT_PAUSED = frozenset(
    {"off", "on", "idle", "playing", "standby", "buffering"} | _NOT_ANSWERING
)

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
EXPECTED = {row.intent: row for row in EXPECTED_ROWS}


def test_the_table_plans_exactly_these_intents_and_no_other() -> None:
    assert len(EXPECTED) == len(EXPECTED_ROWS), "an intent is written out twice above"
    assert set(INTENT_TABLE) == set(EXPECTED)


@pytest.mark.parametrize("intent", sorted(EXPECTED))
def test_a_row_says_what_its_intent_means_and_repeats_its_handlers_filters(intent: str) -> None:
    row, expected = INTENT_TABLE[intent], EXPECTED[intent]

    assert row.kind is expected.kind, "the action a sentence of this intent asks for"
    assert row.domains == expected.domains
    assert row.required_features == expected.required_features
    assert row.skip_states == expected.skip_states
    assert (row.value_slot, row.unit) == (expected.value_slot, expected.unit)
    assert row == expected


def test_no_two_intents_ask_for_the_same_action() -> None:
    kinds = [row.kind for row in INTENT_TABLE.values()]

    assert len(set(kinds)) == len(kinds), "a copied row that kept its neighbour's action"
