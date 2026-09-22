"""From a spoken sentence to the service Home Assistant is asked for, through the REAL server.

The planner's own tests stop at the plan, and the service table's at the table. What a person
notices is a blind going the wrong way or a speaker at full volume: a swapped verb in the intent
table, or a percentage handed on as a fraction, shows only where the plan meets policy, the
service table and the executor. So every row of the table is spoken once here, to the server as
it ships (`tests/e2e/harness.py`), and the in-memory house says what it was asked to do.

The kitchen node speaks. What its key may not do alone (the lounge's blind and thermostat, the
vacuum) it confirms with its button, as a person would.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import pytest

from haso_house.domain import EntityId, Recognition
from haso_house.fast_path import INTENT_TABLE
from haso_house.house_model import REGISTRY_QUIET_S
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse
from tests.e2e.harness import Answer, Cottage, open_cottage
from tests.fast_path.rig import heard

COOKING = EntityId("scene.kitchen_cooking")
VACUUM = EntityId("vacuum.downstairs")
PENDANT = EntityId("light.kitchen_pendant")
PLAY_PAUSE_VOLUME_AND_SKIP = 1 | 4 | 16 | 32 | 16384
START_AND_RETURN = 16 | 8192


@dataclass(frozen=True, slots=True)
class Spoken:
    """One sentence: what Home Assistant makes of it, and the one call it must end in."""

    said: str
    heard: Recognition
    service: str
    data: dict[str, float] = field(default_factory=dict[str, float])
    while_it_is: str | None = None

    @property
    def target(self) -> EntityId:
        return self.heard.candidates[0]


def _media(said: str, intent: str, service: str, while_it_is: str) -> Spoken:
    return Spoken(said, heard(intent, Elm.kitchen_speaker), service, while_it_is=while_it_is)


ROWS = (
    Spoken(
        "turn on the kitchen ceiling", heard("HassTurnOn", Elm.kitchen_ceiling), "light.turn_on"
    ),
    Spoken("kitchen ceiling off", heard("HassTurnOff", Elm.kitchen_ceiling), "light.turn_off"),
    Spoken("time to cook", heard("HassTurnOn", COOKING), "scene.turn_on"),
    Spoken(
        "dim the kitchen ceiling to forty percent",
        heard("HassLightSet", Elm.kitchen_ceiling, brightness="40"),
        "light.turn_on",
        {"brightness_pct": 40.0},
    ),
    Spoken(
        "set the lounge to twenty and a half",
        heard("HassClimateSetTemperature", Elm.lounge_thermostat, temperature="20.5"),
        "climate.set_temperature",
        {"temperature": 20.5},
    ),
    Spoken(
        "volume to thirty percent",
        heard("HassSetVolume", Elm.kitchen_speaker, volume_level="30"),
        "media_player.volume_set",
        {"volume_level": 0.3},
        while_it_is="playing",
    ),
    _media("pause", "HassMediaPause", "media_player.media_pause", "playing"),
    _media("resume", "HassMediaUnpause", "media_player.media_play", "paused"),
    _media("next song", "HassMediaNext", "media_player.media_next_track", "playing"),
    _media("go back a song", "HassMediaPrevious", "media_player.media_previous_track", "playing"),
    Spoken("open the lounge blind", heard("HassTurnOn", Elm.lounge_blind), "cover.open_cover"),
    Spoken("close the lounge blind", heard("HassTurnOff", Elm.lounge_blind), "cover.close_cover"),
    Spoken("raise the lounge blind", heard("HassOpenCover", Elm.lounge_blind), "cover.open_cover"),
    Spoken(
        "lower the lounge blind", heard("HassCloseCover", Elm.lounge_blind), "cover.close_cover"
    ),
    Spoken(
        "set the lounge blind to fifty percent",
        heard("HassSetPosition", Elm.lounge_blind, position="50"),
        "cover.set_cover_position",
        {"position": 50.0},
    ),
    Spoken("start the vacuum", heard("HassVacuumStart", VACUUM), "vacuum.start"),
    Spoken(
        "send the vacuum home", heard("HassVacuumReturnToBase", VACUUM), "vacuum.return_to_base"
    ),
    Spoken("turn on the pendant", heard("HassTurnOn", PENDANT), "light.turn_on"),
)
BY_SENTENCE = {spoken.said: spoken for spoken in ROWS}
IN_ELM_COTTAGE = [spoken for spoken in ROWS if spoken.target != PENDANT]


def _furnish(house: FakeHouse) -> None:
    """Teach the recogniser every sentence, and give two devices what their handlers require.

    Elm Cottage's speaker cannot skip a track and its vacuum reports no feature at all.
    """
    entities = {entity.entity_id: entity for entity in house.registries().entities}
    speaker, vacuum = entities[Elm.kitchen_speaker], entities[VACUUM]
    house.update_entity(replace(speaker, supported_features=PLAY_PAUSE_VOLUME_AND_SKIP))
    house.update_entity(replace(vacuum, supported_features=START_AND_RETURN))
    for spoken in ROWS:
        house.script_sentence(spoken.said, spoken.heard)


async def _is_in_its_state(cottage: Cottage, spoken: Spoken) -> None:
    if spoken.while_it_is is not None:
        cottage.house.set_state(spoken.target, spoken.while_it_is)
        await cottage.clock.settle()


def _arguments(said: str, key: str) -> dict[str, str]:
    return {"text": said, "idempotency_key": key}


async def _say(cottage: Cottage, said: str, key: str = "turn-1") -> Answer:
    """Say one sentence as the kitchen node, and press its button when the server asks for it."""
    answer = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", _arguments(said, key))
    if answer.outcome == ("needs_confirmation", "witness_required"):
        answer = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY,
            _arguments(said, key),
            answer.state,
            Elm.kitchen_button,
            tool="handle_utterance",
        )
    return answer


def _asked_of_the_house(
    cottage: Cottage,
) -> list[tuple[str, tuple[EntityId, ...], dict[str, object]]]:
    return [
        (call.service.dotted, call.entity_ids, dict(call.data))
        for call in cottage.link.service_calls
    ]


def test_every_row_of_the_intent_table_is_spoken_here() -> None:
    assert {spoken.heard.intent for spoken in ROWS} == set(INTENT_TABLE), (
        "a new row needs a sentence above: nothing else shows which way its blind would go"
    )


@pytest.mark.parametrize("spoken", IN_ELM_COTTAGE, ids=lambda spoken: spoken.said)
async def test_a_sentence_ends_in_the_one_service_call_a_person_meant(spoken: Spoken) -> None:
    async with open_cottage(_furnish) as cottage:
        await _is_in_its_state(cottage, spoken)

        answer = await _say(cottage, spoken.said)

        assert answer.outcome == ("ok", None)
        assert "say" not in answer.envelope, "a complete success is silent"
        assert answer.detail == {  # all a client has to write its history from
            "replayed": False,
            "intent": spoken.heard.intent,
            "changed": [spoken.target],
            "failed": [],
        }
        assert _asked_of_the_house(cottage) == [(spoken.service, (spoken.target,), spoken.data)]


_REPLAY_COMES_TOO_LATE = (
    "docs/CONTRACTS.md section 3 promises the stored result for the same client, key and "
    "arguments within 60 s. The replay memory sits in the executor, BEHIND planning and policy "
    "(src/haso_house/usecases/control.py, FastPathService.handle_utterance): a repeat is planned "
    "again on the state its own first run left, and judged again by policy"
)


@pytest.mark.parametrize(
    "said",
    [
        "dim the kitchen ceiling to forty percent",
        pytest.param(
            "pause",
            marks=pytest.mark.xfail(
                strict=True, reason=f"{_REPLAY_COMES_TOO_LATE}; a paused speaker reads as a miss"
            ),
        ),
        pytest.param(
            "set the lounge blind to fifty percent",
            marks=pytest.mark.xfail(
                strict=True, reason=f"{_REPLAY_COMES_TOO_LATE}; the button is asked for again"
            ),
        ),
    ],
)
async def test_a_repeat_of_a_call_that_was_carried_out_is_a_replay_and_touches_nothing(
    said: str,
) -> None:
    # The node never got the answer and sends the SAME call again. Told anything but "that was
    # done", it hands the sentence to its model, or asks for the button, for a thing that is done.
    async with open_cottage(_furnish) as cottage:
        await _is_in_its_state(cottage, BY_SENTENCE[said])
        first = await _say(cottage, said)
        done = _asked_of_the_house(cottage)
        assert (first.outcome, len(done)) == (("ok", None), 1)

        again = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", _arguments(said, "turn-1"))

        assert again.outcome == ("ok", None)
        assert again.detail == first.detail | {"replayed": True}
        assert _asked_of_the_house(cottage) == done


async def test_the_next_turn_is_planned_on_what_the_house_reports_now() -> None:
    async with open_cottage(_furnish) as cottage:
        cottage.house.set_state(Elm.kitchen_speaker, "playing")
        await cottage.clock.settle()

        paused = await _say(cottage, "pause", "turn-1")
        again = await _say(cottage, "pause", "turn-2")  # a new turn, and nothing is playing now
        resumed = await _say(cottage, "resume", "turn-3")

        assert (paused.outcome, resumed.outcome) == (("ok", None), ("ok", None))
        assert again.outcome == ("miss", "not_recognised")
        assert "say" not in again.envelope, "the words go on to the client's model"
        assert [service for service, _, _ in _asked_of_the_house(cottage)] == [
            "media_player.media_pause",
            "media_player.media_play",
        ]
        assert cottage.state_of(Elm.kitchen_speaker) == "playing"


async def test_a_sentence_said_while_the_registries_move_is_not_planned_on_the_old_picture() -> (
    None
):
    async with open_cottage(_furnish) as cottage:
        cottage.house.rename(Elm.kitchen_ceiling, PENDANT)  # Home Assistant already matches it

        during = await _say(cottage, "turn on the pendant", "turn-1")
        nothing_yet = _asked_of_the_house(cottage)
        await cottage.clock.advance(REGISTRY_QUIET_S)
        after = await _say(cottage, "turn on the pendant", "turn-2")

        assert during.outcome == ("unavailable", "house_not_synced"), (
            "on the old picture the pendant does not exist: a miss would hand a command the "
            "house understood to the client's model"
        )
        assert nothing_yet == []
        assert after.outcome == ("ok", None)
        assert _asked_of_the_house(cottage) == [("light.turn_on", (PENDANT,), {})]
