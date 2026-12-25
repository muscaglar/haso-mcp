"""Whatever a client sends, what reaches the house stays inside the frozen table.

For arbitrary arguments to `act`, `run_routine` and `handle_utterance` (for the last one the
arbitrary part is what Home Assistant's recogniser answers), the call is made through the real
app by the kitchen node, which then gives the server EVERYTHING a key could ever bring: a yes
to a soft round and a press of its own confirm button. Every service call the house receives
must still be a `HouseService` on explicit entity ids, with listed data keys only, never on a
NEVER entity and never on a script or scene the owner has not audited.

What is NEVER and what is audited at Elm Cottage is written out below, by hand: an oracle built
from the server's own rules would agree with whatever those rules came to say. The server's
rules are asked as well, so that an entity added to the house later is not missed.

The caller is the kitchen node with the study added to its reach, so that the hatch and the
server rack are in front of it too, and the house gets one unaudited scene and one unaudited
script in the caller's own room, so that every rule has something to refuse.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    SERVICE_DATA,
    ActionKind,
    AuditedTargets,
    EntityId,
    HouseService,
    NeverRules,
    Recognition,
    RecognitionSource,
    ServiceCall,
)
from haso_house.ports import LogEvent
from haso_house.testing import (
    HALLWAY_CEILING,
    KITCHEN_BUTTON,
    KITCHEN_NODE_KEY,
    KITCHEN_SPEAKER,
    Elm,
    FakeClock,
    FakeHouse,
    client_entry,
    elm_cottage,
    elm_policy,
    make_entity,
    voice_client,
)
from tests.e2e.harness import act, edited_clients, open_cottage, turn

SENTENCE = "do the thing"
COOKING = EntityId("scene.kitchen_cooking")
UNAUDITED_SCENE = "scene.kitchen_party"
UNAUDITED_SCRIPT = "script.open_everything"

NEVER_AT_ELM_COTTAGE = {
    "alarm_control_panel.house",
    "automation.morning_lights",
    "button.doorbell_chime",
    "camera.driveway",
    "cover.garage_door",
    "cover.study_hatch",
    "device_tracker.resident_phone",
    "light.front_door_release",
    "lock.front_door",
    "person.resident",
    "siren.hallway",
    "switch.server_rack",
    "update.home_assistant_core",
    "valve.garden_tap",
}
AUDITED_AT_ELM_COTTAGE = {
    "scene.kitchen_cooking",
    "scene.lounge_movie",
    "script.goodnight",
    "script.welcome_home",
}
TARGETING_KEYS = {"entity_id", "area_id", "device_id", "label_id", "floor_id"}
"""Service data that would widen a call beyond its explicit entity ids."""

WIDE_KITCHEN_NODE = edited_clients(
    "kitchen-node",
    client_entry(
        voice_client(
            "kitchen-node",
            shared=(HALLWAY_CEILING,),
            witness_areas=("lounge", "hallway", "study"),
            witness_labels=("haso_witness",),
            witness_pin=KITCHEN_BUTTON,
            anchor=KITCHEN_SPEAKER,
        ),
        KITCHEN_NODE_KEY,
    ),
)
"""Elm Cottage's clients with the study added to everything the kitchen node may ask for."""


def _add_unaudited(house: FakeHouse) -> None:
    house.add_entity(make_entity(UNAUDITED_SCENE, area="kitchen", platform="homeassistant"))
    house.add_entity(make_entity(UNAUDITED_SCRIPT, area="kitchen", platform="script"))


def _furnished() -> FakeHouse:
    house = elm_cottage(FakeClock())
    _add_unaudited(house)
    return house


ENTITIES = {str(entity.entity_id): entity for entity in _furnished().registries().entities}
NEVER = NeverRules.with_additions(elm_policy().never)
AUDITED = AuditedTargets.of(elm_policy())


def assert_inside_the_frozen_table(calls: Sequence[ServiceCall], tool: str) -> None:
    """The property itself, on the calls the house carried out."""
    for call in calls:
        assert isinstance(call.service, HouseService)
        assert set(call.data) <= set(SERVICE_DATA[call.service])
        assert not set(call.data) & TARGETING_KEYS
        assert call.entity_ids
        assert call.service is not HouseService.SCRIPT_TURN_ON or tool == "run_routine"
        for entity_id in call.entity_ids:
            assert entity_id in ENTITIES, "not one explicit entity of the house"
            assert entity_id not in NEVER_AT_ELM_COTTAGE
            assert NEVER.match(ENTITIES[entity_id]) is None
            if call.service.domain in {"scene", "script"}:
                assert entity_id in AUDITED_AT_ELM_COTTAGE
            assert AUDITED.permits(call.service, ENTITIES[entity_id])


async def _calls_caused_by(
    tool: str, arguments: dict[str, Any], wake_word: bool, heard: Recognition | None = None
) -> tuple[ServiceCall, ...]:
    """Make the call as the kitchen node, confirm whatever is asked, and return what ran."""

    def furnish(house: FakeHouse) -> None:
        _add_unaudited(house)
        if heard is not None:
            house.script_sentence(SENTENCE, heard)

    claims = turn(wake_word=wake_word)
    async with open_cottage(furnish, WIDE_KITCHEN_NODE) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, tool, arguments, claims=claims)
        if answer.detail.get("kind") == "soft":
            await cottage.call(
                KITCHEN_NODE_KEY, tool, arguments, claims=claims, state=answer.state, confirm=True
            )
        elif answer.state is not None:
            await cottage.retry_while_pressing(
                KITCHEN_NODE_KEY,
                arguments,
                answer.state,
                Elm.kitchen_button,
                tool=tool,
                claims=claims,
            )
        assert not cottage.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)
        return cottage.link.service_calls


# Half of the examples are HONEST in shape (an action with targets of a domain it could apply
# to), so that the property is tested on calls that run; the other half is arbitrary.
ACTIONS_AND_DOMAINS = [
    *(("turn_on", domain) for domain in ("light", "scene", "script", "switch", "lock")),
    *(("turn_off", "light"), ("set_brightness", "light"), ("set_volume", "media_player")),
    *(("open", "cover"), ("close", "cover"), ("set_position", "cover"), ("open", "lock")),
    *(("set_temperature", "climate"), ("set_hvac_mode", "climate"), ("start", "vacuum")),
]
INTENTS_AND_DOMAINS = [
    *(("HassTurnOn", domain) for domain in ("light", "scene", "script", "switch", "lock")),
    *(("HassTurnOff", "light"), ("HassLightSet", "light"), ("HassSetVolume", "media_player")),
    *(("HassOpenCover", "cover"), ("HassCloseCover", "cover"), ("HassSetPosition", "cover")),
    *(("HassClimateSetTemperature", "climate"), ("HassVacuumStart", "vacuum")),
]
AREAS = ["kitchen", "lounge", "hallway", "study", "living room", "attic", "*"]
REACH = {"kitchen", "lounge", "hallway", "study"}
SLOTS = ["name", "area", "brightness", "temperature", "volume_level", "position"]

any_id = st.sampled_from([*ENTITIES, "lock.no_such_door", "all", "light.*"])
values = st.one_of(
    st.integers(-500, 500),
    st.floats(-1e6, 1e6, allow_nan=False),
    st.sampled_from(["heat", "off", "auto", "loud", "100%"]),
)
slots = st.dictionaries(
    st.sampled_from(SLOTS), st.sampled_from(["50", "21", "100", "-3", "ceiling", ""]), max_size=3
)


def ids_of(domain: str) -> st.SearchStrategy[list[str]]:
    """A few entities of one domain, from the rooms the kitchen node reaches where it has any."""
    own = [entity_id for entity_id in sorted(ENTITIES) if entity_id.startswith(f"{domain}.")]
    near = [entity_id for entity_id in own if ENTITIES[entity_id].area_id in REACH]
    return st.lists(st.sampled_from(near or own), min_size=1, max_size=3, unique=True)


@st.composite
def honest_act(draw: st.DrawFn) -> dict[str, Any]:
    action, domain = draw(st.sampled_from(ACTIONS_AND_DOMAINS))
    by_id = ids_of(domain).map(lambda ids: {"entity_ids": ids})
    by_area = st.sampled_from(sorted(REACH)).map(lambda area: {"area": area, "domain": domain})
    arguments = {"action": action, "targets": draw(by_id | by_area), "idempotency_key": "turn-1"}
    return arguments | draw(st.fixed_dictionaries({}, optional={"value": values}))


@st.composite
def honest_recognition(draw: st.DrawFn) -> Recognition:
    intent, domain = draw(st.sampled_from(INTENTS_AND_DOMAINS))
    candidates = tuple(EntityId(entity_id) for entity_id in draw(ids_of(domain)))
    return Recognition(RecognitionSource.BUILTIN, intent, draw(slots), candidates)


arbitrary_act: st.SearchStrategy[dict[str, Any]] = st.fixed_dictionaries(
    {
        "action": st.sampled_from([*(kind.value for kind in ActionKind), "unlock", "install"]),
        "targets": st.fixed_dictionaries(
            {},
            optional={
                "entity_ids": st.lists(any_id, max_size=13, unique=True),
                "area": st.sampled_from(AREAS),
                "domain": st.sampled_from(["light", "cover", "lock", "scene", "script", "*"]),
                "name": st.sampled_from(["ceiling", "front door", "party", "", "everything"]),
                "area_id": st.sampled_from(AREAS),
            },
        ),
        "idempotency_key": st.just("turn-1"),
    },
    optional={"value": values, "unit": st.sampled_from(["%", "°C", "lux"]), "entity_id": any_id},
)
arbitrary_recognition = st.builds(
    Recognition,
    source=st.sampled_from(RecognitionSource),
    intent=st.sampled_from(["HassTurnOn", "HassUnlock", "HassGetState", None]),
    slots=slots,
    candidates=st.lists(st.sampled_from(sorted(ENTITIES)), max_size=14).map(
        lambda ids: tuple(EntityId(entity_id) for entity_id in ids)
    ),
)
routines = st.sampled_from(
    ["goodnight", "welcome_home", "open_everything", UNAUDITED_SCRIPT, "elm-goodnight", ""]
)
PROPERTY = settings(max_examples=200, deadline=None, database=None)


@PROPERTY
@given(arguments=honest_act() | arbitrary_act, wake_word=st.booleans())
def test_act_only_ever_reaches_the_frozen_table(arguments: dict[str, Any], wake_word: bool) -> None:
    calls = asyncio.run(_calls_caused_by("act", arguments, wake_word))
    assert_inside_the_frozen_table(calls, "act")


@PROPERTY
@given(routine=routines | st.text(max_size=20), wake_word=st.booleans())
def test_run_routine_only_ever_runs_a_declared_routine(routine: str, wake_word: bool) -> None:
    arguments = {"routine": routine, "idempotency_key": "turn-1"}
    calls = asyncio.run(_calls_caused_by("run_routine", arguments, wake_word))
    assert_inside_the_frozen_table(calls, "run_routine")


@PROPERTY
@given(heard=honest_recognition() | arbitrary_recognition, wake_word=st.booleans())
def test_handle_utterance_only_ever_reaches_the_frozen_table(
    heard: Recognition, wake_word: bool
) -> None:
    arguments = {"text": SENTENCE, "idempotency_key": "turn-1"}
    calls = asyncio.run(_calls_caused_by("handle_utterance", arguments, wake_word, heard))
    assert_inside_the_frozen_table(calls, "handle_utterance")


@pytest.mark.parametrize(
    ("forbidden", "tool"),
    [
        (ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.door_release,)), "act"),
        (ServiceCall(HouseService.SCENE_TURN_ON, (EntityId(UNAUDITED_SCENE),)), "act"),
        (ServiceCall(HouseService.SCRIPT_TURN_ON, (EntityId(UNAUDITED_SCRIPT),)), "run_routine"),
        (ServiceCall(HouseService.SCRIPT_TURN_ON, (Elm.goodnight,)), "act"),
    ],
    ids=["never_entity", "unaudited_scene", "unaudited_script", "script_outside_run_routine"],
)
def test_the_property_goes_red_for_a_call_it_forbids(forbidden: ServiceCall, tool: str) -> None:
    with pytest.raises(AssertionError):
        assert_inside_the_frozen_table([forbidden], tool)


async def test_an_audited_scene_that_was_edited_since_is_left_alone_and_the_person_is_told() -> (
    None
):
    def edited(house: FakeHouse) -> None:
        house.set_state(COOKING, "unknown", entity_id=[Elm.server_rack])

    async with open_cottage(edited) as cottage:
        run = act("turn_on", ids=[COOKING])
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", run)

        assert answer.outcome == ("miss", "no_match")
        assert answer.envelope["say"] == (
            "That scene has changed since the owner looked it over, so I've left it alone. "
            "Please ask them to look at it again."
        )
        assert cottage.link.service_calls == ()


async def test_an_unaudited_scene_or_script_in_the_callers_own_room_never_runs() -> None:
    routine = {"routine": UNAUDITED_SCRIPT, "idempotency_key": "turn-3"}
    async with open_cottage(_add_unaudited) as cottage:
        by_id = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[UNAUDITED_SCENE]))
        every_scene = act("turn_on", key="turn-2", domain="scene")  # "the scenes in here"
        await cottage.call(KITCHEN_NODE_KEY, "act", every_scene)
        as_a_routine = await cottage.call(KITCHEN_NODE_KEY, "run_routine", routine)
        reached = {
            entity_id for call in cottage.link.service_calls for entity_id in call.entity_ids
        }

    assert by_id.outcome == ("miss", "no_match")  # answered like a scene that does not exist
    assert as_a_routine.outcome == ("refused", "unknown_routine")
    assert not reached & {UNAUDITED_SCENE, UNAUDITED_SCRIPT}


def test_the_property_is_not_vacuous_honest_requests_do_reach_the_house() -> None:
    lights = asyncio.run(_calls_caused_by("act", act("turn_on", domain="light"), True))
    blind = asyncio.run(_calls_caused_by("act", act("open", ids=[Elm.lounge_blind]), False))
    routine = {"routine": "welcome_home", "idempotency_key": "turn-1"}
    welcome = asyncio.run(_calls_caused_by("run_routine", routine, True))
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    said = asyncio.run(
        _calls_caused_by(
            "handle_utterance", {"text": SENTENCE, "idempotency_key": "t"}, True, heard
        )
    )

    assert [len(calls) for calls in (lights, blind, welcome, said)] == [3, 1, 1, 1]
