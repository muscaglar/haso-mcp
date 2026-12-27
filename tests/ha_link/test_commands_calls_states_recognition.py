"""The actuating frame and its refusals, the state dump, and recognition that executes nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    MAX_EVENT_SUMMARY_LENGTH,
    SERVICE_DATA,
    TARGET_KEYS,
    AgendaWindow,
    CalendarEvent,
    CallService,
    DataField,
    EntityId,
    FetchHistory,
    FetchLogbook,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    GetCalendarEvents,
    HaRequest,
    HouseService,
    RecogniseSentence,
    RecognitionSource,
    RecorderWindow,
    ServiceCall,
)
from haso_house.ha.commands import HaDecodeError, HaEncodeError, decode, encode, follow_up
from tests.ha_link.harness import state_json

TABLE = {(service.domain, service.service) for service in HouseService}
OBJECT_IDS = st.from_regex(r"[a-z0-9_]{1,24}", fullmatch=True)


def _values(spec: DataField) -> st.SearchStrategy[Any]:
    if spec.flag:
        return st.booleans()
    if spec.words:
        return st.sampled_from(sorted(spec.words))
    if spec.size:  # a colour: so many whole numbers inside the range
        level = st.integers(min_value=int(spec.low), max_value=int(spec.high))
        return st.lists(level, min_size=spec.size, max_size=spec.size)
    if spec.whole:  # a script's minutes
        return st.integers(min_value=int(spec.low), max_value=int(spec.high))
    return st.floats(min_value=spec.low, max_value=spec.high, allow_nan=False)


@st.composite
def service_calls(draw: st.DrawFn) -> ServiceCall:
    """Any call `ServiceCall` itself accepts: any service, 1 to 12 targets, any allowed data."""
    service = draw(st.sampled_from(list(HouseService)))
    object_ids = draw(st.lists(OBJECT_IDS, min_size=1, max_size=12, unique=True))
    data = {
        key: draw(_values(spec))
        for key, spec in SERVICE_DATA[service].items()
        if spec.required or draw(st.booleans())
    }
    return ServiceCall(
        service, tuple(EntityId(f"{service.domain}.{name}") for name in object_ids), data
    )


def forged(call: ServiceCall, **fields: object) -> ServiceCall:
    """Overwrite fields of a frozen call the way only a bug or an attacker would."""
    for name, value in fields.items():
        object.__setattr__(call, name, value)
    return call


def lounge_lamp_on(**data: Any) -> ServiceCall:
    return ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId("light.lounge_lamp"),), data)


@settings(database=None, deadline=None, max_examples=200)
@given(call=service_calls())
def test_every_actuating_frame_is_a_table_service_on_an_explicit_entity_list(
    call: ServiceCall,
) -> None:
    frames: tuple[Any, ...] = encode(CallService(call))
    (frame,) = frames

    assert frame["type"] == "call_service"
    assert (frame["domain"], frame["service"]) in TABLE
    assert (frame["domain"], frame["service"]) == call.service.value
    assert set(frame) <= {"type", "domain", "service", "target", "service_data"}
    target: dict[str, list[str]] = frame["target"]
    assert set(target) == {"entity_id"}
    assert target["entity_id"] == list(call.entity_ids)
    assert all(entity_id.startswith(f"{call.service.domain}.") for entity_id in target["entity_id"])
    data: dict[str, Any] = frame.get("service_data", {})
    assert not TARGET_KEYS & set(data)
    if call.service is HouseService.SCRIPT_TURN_ON and data:  # a length, as the script's variable
        assert set(data) == {"variables"}
        data = data["variables"]
    assert set(data) <= set(SERVICE_DATA[call.service])
    assert data == dict(call.data)


@settings(database=None, deadline=None, max_examples=200)
@given(
    call=service_calls(),
    key=st.sampled_from(sorted(TARGET_KEYS)),
    value=st.one_of(st.just("kitchen"), st.just("all"), st.lists(st.just("light.hallway_ceiling"))),
)
def test_a_target_key_forged_into_the_data_never_leaves_the_codec(
    call: ServiceCall, key: str, value: object
) -> None:
    widened = forged(call, data={**call.data, key: value})

    with pytest.raises(HaEncodeError, match="target keys"):
        encode(CallService(widened))


def test_the_frame_for_a_light_is_exactly_what_home_assistant_expects() -> None:
    call = ServiceCall(
        HouseService.LIGHT_TURN_ON,
        (EntityId("light.kitchen_ceiling"), EntityId("light.kitchen_counter")),
        {"brightness_pct": 40},
    )

    assert encode(CallService(call)) == (
        {
            "type": "call_service",
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": ["light.kitchen_ceiling", "light.kitchen_counter"]},
            "service_data": {"brightness_pct": 40},
        },
    )


def test_a_routines_length_is_the_one_variable_of_its_script_and_no_length_is_no_data() -> None:
    script = (EntityId("script.fountain_off"),)

    (plain,) = encode(CallService(ServiceCall(HouseService.SCRIPT_TURN_ON, script)))
    (timed,) = encode(
        CallService(ServiceCall(HouseService.SCRIPT_TURN_ON, script, {"minutes": 360}))
    )

    assert plain == {
        "type": "call_service",
        "domain": "script",
        "service": "turn_on",
        "target": {"entity_id": ["script.fountain_off"]},
    }
    assert timed == {**plain, "service_data": {"variables": {"minutes": 360}}}


def test_a_call_without_data_sends_no_data_and_its_reply_decodes_to_nothing() -> None:
    request = CallService(ServiceCall(HouseService.COVER_STOP, (EntityId("cover.lounge_blind"),)))

    (frame,) = encode(request)

    assert "service_data" not in frame
    assert decode(request, [{"context": {"id": "01HZX"}}]) is None


def _forgeries(refusal: str, field: str, *values: object) -> list[Any]:
    return [pytest.param({field: value}, refusal, id=f"{field}={value!r}") for value in values]


@pytest.mark.parametrize(
    ("forgery", "refusal"),
    [
        *_forgeries("frozen service table", "service", ("lock", "unlock")),
        *_forgeries(
            "explicit entity id",
            "entity_ids",
            (),
            ("all",),
            ("light.*",),
            ("LIGHT.LOUNGE_LAMP",),
            ("kitchen",),
        ),
        *_forgeries("another domain", "entity_ids", ("lock.front_door",)),
        *_forgeries(
            "does not accept",
            "data",
            {"transition": 5},
            {"brightness_pct": 400},
            {"brightness_pct": True},
            {"brightness_pct": "full"},
        ),
    ],
)
def test_a_forged_call_is_refused_by_the_codec_whichever_part_was_forged(
    forgery: dict[str, object], refusal: str
) -> None:
    call = forged(lounge_lamp_on(), **forgery)

    with pytest.raises(HaEncodeError, match=refusal):
        encode(CallService(call))


def test_a_refusal_never_repeats_a_forged_value() -> None:
    call = forged(lounge_lamp_on(), data={"area_id": "the-whole-of-elm-cottage"})

    with pytest.raises(HaEncodeError) as refusal:
        encode(CallService(call))

    assert "elm-cottage" not in str(refusal.value)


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


@pytest.mark.parametrize("device_id", [None, "device-kitchen-speaker"])
def test_recognition_uses_the_command_that_executes_nothing(device_id: str | None) -> None:
    (frame,) = encode(RecogniseSentence("turn on the lounge lamp", "en-GB", device_id))

    anchored = {} if device_id is None else {"device_id": device_id}
    assert frame == {
        "type": "conversation/agent/homeassistant/debug",
        "sentences": ["turn on the lounge lamp"],
        "language": "en-GB",
        **anchored,
    }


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
        [{"intent": {"name": "HassTurnOn"}, "match": False, "source": "builtin"}],
        [{"match": True, "intent": "HassTurnOn"}],
    ],
    ids=["no verdict", "not a match", "an intent that is no object"],
)
def test_anything_short_of_a_full_match_is_nothing_matched(results: list[Any]) -> None:
    recognition = decode(RecogniseSentence("what a day", "en-GB"), [{"results": results}])

    assert recognition.source is RecognitionSource.NONE
    assert recognition.candidates == ()


# ------------------------------------------------------------------ the household's calendar read


_DAY = datetime(2026, 3, 2, tzinfo=UTC)


def _calendar_request() -> GetCalendarEvents:
    return GetCalendarEvents(EntityId("calendar.family"), AgendaWindow(_DAY, _DAY + timedelta(1)))


def test_the_calendar_read_is_one_response_only_service_on_one_explicit_calendar() -> None:
    (frame,) = encode(_calendar_request())

    assert frame == {
        "type": "call_service",
        "domain": "calendar",
        "service": "get_events",
        "target": {"entity_id": ["calendar.family"]},
        "service_data": {
            "start_date_time": "2026-03-02T00:00:00+00:00",
            "end_date_time": "2026-03-03T00:00:00+00:00",
        },
        "return_response": True,
    }


def test_a_calendar_reply_keeps_start_end_and_a_cut_one_line_summary_and_nothing_else() -> None:
    timed = {
        "start": "2026-03-02T10:00:00+00:00",
        "end": "2026-03-02T10:30:00+00:00",
        "summary": "\x1b[31m\x00Den\x07\u202etist\x7f\n" + "\x1b" * 200 + "x" * 200,
        "description": "door code 4711",
        "location": "12 Elm Lane",
        "attendees": ["alice@elm-cottage.example"],
        "url": "https://calendar.invalid/e/1",
    }
    all_day = {"start": "2026-03-02", "end": "2026-03-03"}
    reply = {"context": {}, "response": {"calendar.family": {"events": [timed, all_day]}}}

    first, second = decode(_calendar_request(), [cast("Any", reply)])

    assert (first.all_day, second.all_day, second.summary) == (False, True, "")
    # One printable line: the escape, NUL, bell, direction override and DEL are gone BEFORE the cut.
    assert first.summary.startswith("[31mDentist x") and first.summary.isprintable()
    assert len(first.summary) == MAX_EVENT_SUMMARY_LENGTH
    assert "4711" not in repr(first) and "Elm Lane" not in repr(first)
    assert set(CalendarEvent.__slots__) == {"start", "end", "all_day", "summary"}


# ------------------------------------------------------ a reply that is not what was asked for

_WINDOW = RecorderWindow((LAMP,), _DAY, _DAY + timedelta(hours=1))
_LAMP_STATE = state_json(LAMP)
_FAMILY_EVENTS = {"calendar.family": {"events": [{"end": "2026-03-03"}]}}


def _wrong(request: HaRequest[Any], *replies: object) -> list[Any]:
    name = type(request).__name__
    return [pytest.param(request, reply, id=f"{name}-{n}") for n, reply in enumerate(replies)]


@pytest.mark.parametrize(
    ("request_", "reply"),
    [
        *_wrong(
            FetchStates(),
            "not a list",
            ["not a state"],
            [{"entity_id": LAMP}],
            [state_json(LAMP, changed="yesterday")],
            [state_json(LAMP, changed="2026-03-02T08:00:00")],  # a time without a zone
            [{**_LAMP_STATE, "state": 1}],
        ),
        *_wrong(
            FetchHistory(_WINDOW),
            "not an object",
            {LAMP: "not a list"},
            {LAMP: ["not a row"]},
            {LAMP: [{"lu": 1.0}]},
            {LAMP: [{"s": "on"}]},
            {LAMP: [{"s": "on", "lu": 1e30}]},
        ),
        *_wrong(FetchStatistics(_WINDOW), [1, 2, 3]),
        *_wrong(FetchLogbook(_WINDOW), "not a list", ["not a row"], [{"name": "no time"}]),
        *_wrong(
            FetchSystemLog(),
            "not a list",
            [{"level": "LOUD", "timestamp": 1.0}],
            [{"level": "ERROR"}],
            [{"timestamp": 1.0}],
        ),
        *_wrong(
            RecogniseSentence("hello", "en-GB"), "not an object", {"results": "not a list"}, {}
        ),
        *_wrong(
            _calendar_request(),
            None,
            {"response": None},
            {"response": {"calendar.other": {"events": []}}},
            {"response": _FAMILY_EVENTS},
        ),
    ],
)
def test_a_reply_of_the_wrong_shape_is_loud_and_never_read_as_an_empty_answer(
    request_: HaRequest[Any], reply: Any
) -> None:
    # "Nothing happened in the last hour" and "no events today" are answers a person acts on.
    with pytest.raises(HaDecodeError):
        decode(request_, [reply])
