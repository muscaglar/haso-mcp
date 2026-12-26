"""A number brought inside a clamp, on the path where nobody but the person hears the answer.

`act` leaves `detail.clamped` to a language model, which words it. A sentence of the fast path is
answered with a chime when the answer has no words, and "heating to 27" would be 23 in silence.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ClampKind,
    NumericClamp,
    Recognition,
    RecognitionSource,
)
from haso_house.testing import LOUNGE_NODE_KEY, Elm, FakeHouse, elm_policy, make_entity
from tests.e2e.harness import act, open_cottage, turn

_VOLUME_SET = 4
"""Home Assistant's own flag of a media player that takes a volume."""


@pytest.mark.parametrize(
    ("number", "applied", "said"),
    [
        (27, 23.0, "I've set it to 23, the most I may."),
        (5, 16.0, "I've set it to 16, the least I may."),
        (20, 20.0, None),
    ],
    ids=["above", "below", "inside"],
)
async def test_a_sentence_beyond_the_clamp_is_answered_with_the_number_that_was_set(
    number: int, applied: float, said: str | None
) -> None:
    text = f"heating to {number}"

    def teach(house: FakeHouse) -> None:
        intent, slots = "HassClimateSetTemperature", {"temperature": str(number)}
        there = (Elm.lounge_thermostat,)
        heard = Recognition(RecognitionSource.BUILTIN, intent, slots, there)
        house.script_sentence(text, heard)

    async with open_cottage(teach) as cottage:
        answer = await cottage.call(
            LOUNGE_NODE_KEY,
            "handle_utterance",
            {"text": text, "idempotency_key": "turn-1"},
            claims=turn(transcript=text),
        )

        assert (answer.outcome, answer.envelope.get("say")) == (("ok", None), said)
        (call,) = cottage.link.service_calls
        assert call.data["temperature"] == applied


async def test_a_number_is_not_said_of_two_players_that_were_given_two() -> None:
    # The television has a clamp of its own. `detail.clamped` is the first one's, and would be
    # wrong of the other.
    policy = elm_policy()
    television = make_entity(
        "media_player.lounge_telly", area="lounge", platform="cast", supported_features=_VOLUME_SET
    )
    own = NumericClamp("elm.telly", ClampKind.SET_VOLUME, 0.0, 30.0, entity=television.ref)
    policy = replace(policy, clamps=(*policy.clamps, own))
    text = "volume to 90"

    def teach(house: FakeHouse) -> None:
        players = (Elm.lounge_speaker, television.entity_id)
        house.add_entity(television, "playing", volume_level=0.1)
        house.set_state(Elm.lounge_speaker, "playing", volume_level=0.1)
        slots = {"volume_level": "90"}
        house.script_sentence(
            text, Recognition(RecognitionSource.BUILTIN, "HassSetVolume", slots, players)
        )

    async with open_cottage(teach, policy=policy) as cottage:
        answer = await cottage.call(
            LOUNGE_NODE_KEY,
            "handle_utterance",
            {"text": text, "idempotency_key": "turn-1"},
            claims=turn(transcript=text),
        )

        assert (answer.outcome, answer.envelope.get("say")) == (
            ("ok", None),
            "I've set them as far as I may.",
        )
        assert len(cottage.link.service_calls) == 2


async def test_a_model_is_left_to_word_the_number_itself() -> None:
    async with open_cottage() as cottage:
        asked = act("set_temperature", value=27, ids=[Elm.lounge_thermostat])

        answer = await cottage.call(LOUNGE_NODE_KEY, "act", asked)

        assert answer.detail["clamped"]["applied"] == 21.0
        assert "say" not in answer.envelope
