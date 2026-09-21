"""One sentence for every row of the intent table, planned end to end.

Policy cannot tell "on" from "off": both are allowed for a light. So the action a plan names is
checked here, row by row, through the planner itself. A new row needs a sentence in this file.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.ids import EntityId
from haso_house.fast_path.intent_table import INTENT_TABLE
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.elm_cottage import Elm
from tests.fast_path.rig import build_rig, entity_ids, heard, planned

VACUUM = EntityId("vacuum.downstairs")


@dataclass(frozen=True, slots=True)
class Sentence:
    """What Home Assistant heard, the house it was heard in, and the plan that must come out."""

    intent: str
    kind: ActionKind
    target: EntityId
    slots: Mapping[str, str] = field(default_factory=dict[str, str])
    value: float | None = None
    unit: str | None = None
    features: int | None = None
    state: str | None = None


SENTENCES = (
    Sentence("HassTurnOn", ActionKind.TURN_ON, Elm.kitchen_ceiling),
    Sentence("HassTurnOff", ActionKind.TURN_OFF, Elm.kitchen_ceiling),
    Sentence(
        "HassLightSet",
        ActionKind.SET_BRIGHTNESS,
        Elm.kitchen_ceiling,
        {"brightness": "40"},
        40,
        "%",
    ),
    Sentence(
        "HassClimateSetTemperature",
        ActionKind.SET_TEMPERATURE,
        Elm.lounge_thermostat,
        {"temperature": "20.5"},
        20.5,
    ),
    Sentence(
        "HassSetVolume",
        ActionKind.SET_VOLUME,
        Elm.kitchen_speaker,
        {"volume_level": "30"},
        30,
        "%",
        state="playing",
    ),
    Sentence("HassMediaPause", ActionKind.MEDIA_PAUSE, Elm.kitchen_speaker, state="playing"),
    Sentence("HassMediaUnpause", ActionKind.MEDIA_PLAY, Elm.kitchen_speaker, state="paused"),
    Sentence(
        "HassMediaNext", ActionKind.MEDIA_NEXT, Elm.kitchen_speaker, features=32, state="playing"
    ),
    Sentence(
        "HassMediaPrevious",
        ActionKind.MEDIA_PREVIOUS,
        Elm.kitchen_speaker,
        features=16,
        state="playing",
    ),
    Sentence("HassOpenCover", ActionKind.OPEN, Elm.lounge_blind),
    Sentence("HassCloseCover", ActionKind.CLOSE, Elm.lounge_blind),
    Sentence(
        "HassSetPosition", ActionKind.SET_POSITION, Elm.lounge_blind, {"position": "50"}, 50, "%"
    ),
    Sentence("HassVacuumStart", ActionKind.START, VACUUM, features=8192),
    Sentence("HassVacuumReturnToBase", ActionKind.RETURN_TO_BASE, VACUUM, features=16),
)


def test_every_row_of_the_table_has_a_sentence_here() -> None:
    assert sorted(sentence.intent for sentence in SENTENCES) == sorted(INTENT_TABLE)


@pytest.mark.parametrize("sentence", SENTENCES, ids=lambda sentence: sentence.intent)
async def test_a_sentence_of_each_intent_plans_that_intents_action(sentence: Sentence) -> None:
    rig = build_rig()
    if sentence.features is not None:
        rig.grant(sentence.target, sentence.features)
    if sentence.state is not None:
        rig.link.house.set_state(sentence.target, sentence.state)
    rig.teach("say the words", heard(sentence.intent, sentence.target, **sentence.slots))

    plan = planned(await rig.plan("say the words"))

    assert plan.kind is sentence.kind
    assert (plan.intent, entity_ids(plan)) == (sentence.intent, [sentence.target])
    assert (plan.value, plan.unit) == (sentence.value, sentence.unit)
    assert rig.link.service_calls == (), "planned, never carried out"
    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert line.fields["intent"] == sentence.intent, "a stock name, so the log may carry it"
