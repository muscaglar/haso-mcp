"""The state dump, one state out of it, and the recogniser that executes nothing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from haso_house.domain.ha_requests import FetchState, FetchStates, HaRequest, RecogniseSentence
from haso_house.domain.ids import EntityId
from haso_house.domain.recognition import RecognitionSource
from haso_house.ha.commands.errors import HaDecodeError, HaEncodeError
from haso_house.ha.commands.replies import decode
from haso_house.ha.commands.requests import encode, follow_up
from tests.ha_link.ha_payloads import state_json

LAMP = EntityId("light.lounge_lamp")


class NotARequest:
    """Something the codec has never heard of.

    Deliberately NOT a subclass of `HaRequest`: the domain's own tests list its subclasses.
    """


UNKNOWN = cast("HaRequest[None]", NotARequest())


def test_all_states_and_one_state_are_both_read_from_the_state_dump() -> None:
    assert encode(FetchStates()) == ({"type": "get_states"},)
    assert encode(FetchState(LAMP)) == ({"type": "get_states"},)
    assert follow_up(FetchStates(), [[]]) == ()


def test_a_state_keeps_its_times_in_utc_and_its_attributes_unfiltered() -> None:
    dump = [
        state_json(
            LAMP,
            "on",
            changed="2026-03-02T09:00:00+01:00",
            updated="2026-03-02T09:05:00+01:00",
            brightness=128,
            entity_picture="/api/image/serve/signed",
        )
    ]

    (state,) = decode(FetchStates(), [dump])

    assert (state.entity_id, state.state) == (LAMP, "on")
    assert state.last_changed == datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    assert state.last_updated == datetime(2026, 3, 2, 8, 5, tzinfo=UTC)
    assert dict(state.attributes) == {
        "brightness": 128,
        "entity_picture": "/api/image/serve/signed",
    }
    writable: Any = state.attributes
    with pytest.raises(TypeError):
        writable["brightness"] = 1


def test_one_state_is_picked_out_and_a_missing_entity_is_none() -> None:
    dump = [state_json("light.kitchen_ceiling", "off"), state_json(LAMP, "on")]

    found = decode(FetchState(LAMP), [dump])
    missing = decode(FetchState(EntityId("light.attic")), [dump])

    assert found is not None
    assert found.state == "on"
    assert missing is None


def test_a_state_without_attributes_gets_none_and_an_unnameable_entity_is_left_out() -> None:
    bare = {key: value for key, value in state_json(LAMP).items() if key != "attributes"}

    states = decode(FetchStates(), [[bare, state_json("Light.Odd-One")]])

    assert [(state.entity_id, dict(state.attributes)) for state in states] == [(LAMP, {})]


@pytest.mark.parametrize(
    "dump",
    [
        "not a list",
        ["not a state"],
        [{"entity_id": "light.lounge_lamp"}],
        [state_json("light.lounge_lamp", changed="yesterday")],
        [state_json("light.lounge_lamp", changed="2026-03-02T08:00:00")],
        [{**state_json("light.lounge_lamp"), "state": 1}],
    ],
)
def test_a_state_dump_of_the_wrong_shape_is_refused(dump: Any) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchStates(), [dump])


def test_a_decode_error_names_the_field_and_never_the_content() -> None:
    with pytest.raises(HaDecodeError) as refusal:
        decode(FetchStates(), [[state_json(LAMP, changed="a secret from elm cottage")]])

    assert "last_changed" in str(refusal.value)
    assert "elm cottage" not in str(refusal.value)


def test_an_unknown_request_type_is_refused_both_ways() -> None:
    with pytest.raises(HaEncodeError, match="NotARequest"):
        encode(UNKNOWN)
    with pytest.raises(HaDecodeError, match="NotARequest"):
        decode(UNKNOWN, [None])


def test_a_request_with_no_result_at_all_cannot_be_decoded() -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchStates(), [])


def test_recognition_uses_the_command_that_executes_nothing() -> None:
    (frame,) = encode(RecogniseSentence("turn on the lounge lamp", "en-GB"))

    assert frame == {
        "type": "conversation/agent/homeassistant/debug",
        "sentences": ["turn on the lounge lamp"],
        "language": "en-GB",
    }


def test_recognition_sends_the_device_id_when_one_is_given() -> None:
    (frame,) = encode(RecogniseSentence("turn on the lights", "en-GB", "device-kitchen-speaker"))

    assert frame["device_id"] == "device-kitchen-speaker"


def test_a_matched_intent_is_reported_with_text_slots_and_matched_candidates_only() -> None:
    verdict = {
        "intent": {"name": "HassLightSet"},
        "slots": {"name": "lounge lamp", "brightness": 40, "area": None, "flag": True},
        "targets": {
            "light.lounge_lamp": {"matched": True},
            "light.lounge_ceiling": {"matched": False},
            "Light.Odd-One": {"matched": True},
        },
        "match": True,
        "source": "builtin",
    }

    recognition = decode(
        RecogniseSentence("dim the lounge lamp", "en-GB"), [{"results": [verdict]}]
    )

    assert recognition.source is RecognitionSource.BUILTIN
    assert recognition.intent == "HassLightSet"
    assert dict(recognition.slots) == {"name": "lounge lamp", "brightness": "40"}
    assert recognition.candidates == (LAMP,)
    assert recognition.matched


def test_a_slot_is_the_value_home_assistant_would_act_on_not_the_words_as_spoken() -> None:
    # "Set the lounge lamp to fifty percent": `slots` repeats the words, `details` has the value.
    verdict = {
        "intent": {"name": "HassLightSet"},
        "slots": {"name": "lounge lamp", "brightness": "fifty", "area": "the lounge"},
        "details": {
            "name": {"name": "name", "value": "Lounge Lamp", "text": "lounge lamp"},
            "brightness": {"name": "brightness", "value": 50, "text": "fifty"},
            "area": {"name": "area", "value": None, "text": "the lounge"},
        },
        "targets": {"light.lounge_lamp": {"matched": True}},
        "match": True,
        "source": "builtin",
    }

    recognition = decode(
        RecogniseSentence("set the lounge lamp to fifty percent", "en-GB"),
        [{"results": [verdict]}],
    )

    assert dict(recognition.slots) == {
        "name": "Lounge Lamp",
        "brightness": "50",
        "area": "the lounge",  # no usable value: the words are the fallback
    }


def test_the_owners_own_sentence_is_an_intent_like_any_other() -> None:
    verdict = {"intent": {"name": "HassTurnOn"}, "match": True, "source": "custom"}

    recognition = decode(RecogniseSentence("let there be light", "en-GB"), [{"results": [verdict]}])

    assert (recognition.source, recognition.intent) == (RecognitionSource.BUILTIN, "HassTurnOn")
    assert recognition.candidates == ()
    assert dict(recognition.slots) == {}


def test_a_sentence_trigger_is_reported_as_one_and_never_as_an_intent() -> None:
    verdict = {"match": True, "source": "trigger", "sentence_template": "movie time"}

    recognition = decode(RecogniseSentence("movie time", "en-GB"), [{"results": [verdict]}])

    assert recognition.source is RecognitionSource.TRIGGER
    assert not recognition.matched


@pytest.mark.parametrize(
    "results",
    [
        [],
        [None],
        [{"intent": {"name": "HassTurnOn"}, "match": False, "source": "builtin"}],
        [{"match": True, "source": "builtin"}],
        [{"match": True, "intent": "HassTurnOn"}],
    ],
)
def test_anything_short_of_a_full_match_is_nothing_matched(results: list[Any]) -> None:
    recognition = decode(RecogniseSentence("what a day", "en-GB"), [{"results": results}])

    assert recognition.source is RecognitionSource.NONE
    assert recognition.candidates == ()


@pytest.mark.parametrize("reply", ["not an object", {"results": "not a list"}, {}])
def test_a_recognition_reply_of_the_wrong_shape_is_refused(reply: Any) -> None:
    with pytest.raises(HaDecodeError):
        decode(RecogniseSentence("hello", "en-GB"), [reply])
