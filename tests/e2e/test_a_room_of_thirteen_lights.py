"""The most ordinary sentence in an ordinary room: "turn off the lounge lights", to its speaker.

At home a room's lights are bulbs AND the groups made of those bulbs. Elm Cottage's lounge is
furnished that way here: nine bulbs, two groups that hold them between them, two more lamps.
Thirteen entities resolve; eleven lights would be switched, and eleven is what is counted. That
is over the default key-alone cap of six, and the lounge speaker has no confirm button. It ASKS
("That's 11 things at once. Shall I go ahead?"), because only the count stands in the way; a yes
runs it, on the key alone. An owner who says `refuse` gets a sentence a person can act on, one who
raises the cap gets no question at all, and whatever ELSE asks for a witness (a label, a service)
is never opened by a yes.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    ClientEntry,
    ClientsDocument,
    DecisionOutcome,
    EntityId,
    EntityLimits,
    ManyWithoutWitness,
    PolicyDocument,
    Recognition,
    RecognitionSource,
    Tier,
)
from haso_house.ports import LogEvent
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    elm_clients,
    elm_policy,
    make_entity,
)
from tests.e2e.harness import LONG_POLL_S, Answer, Cottage, act, open_cottage, turn

SENTENCE = "turn off the lounge lights"
BULBS = [EntityId(f"light.lounge_{name}") for name in ("ceiling", "lamp", "shelf")] + [
    EntityId(f"light.lounge_spot_{number}") for number in range(1, 7)
]
LEFT, RIGHT = EntityId("light.lounge_left"), EntityId("light.lounge_right")
BESIDE = [EntityId("light.lounge_reading"), EntityId("light.lounge_window")]
ROOM = sorted([*BULBS, LEFT, RIGHT, *BESIDE])
"""Thirteen entities, as the room resolves."""
LIGHTS = sorted([*BULBS, *BESIDE])
"""Eleven lights, which is what Home Assistant would switch."""
ALARM_LAMP = EntityId("light.lounge_alarm")
"""A lamp the owner labelled `haso_witness`, which only the scenario that needs it adds."""
ROOMY = replace(elm_policy(), limits=EntityLimits(16, 16))
"""policy.yaml with `limits: {key_alone_max_entities: 16, witness_max_entities: 16}`."""
REFUSING = replace(
    elm_policy(), limits=EntityLimits(many_without_witness=ManyWithoutWitness.REFUSE)
)
"""policy.yaml with `limits: {many_without_witness: refuse}`."""
NO_ROUTINES = replace(elm_policy(), routines=())
ASKED = ("needs_confirmation", "soft_confirmation_required")
WITNESS_REQUIRED = ("needs_confirmation", "witness_required")
WITNESS_UNAVAILABLE = ("refused", "witness_unavailable")
ELEVEN_AT_ONCE = "That's 11 things at once. Shall I go ahead?"
NONE_SET_UP = "That one always needs a confirm button, and none is set up for this speaker."
CLIENTS_LOADED = AuditEvent.CLIENTS_LOADED
ROOM_OFF = act("turn_off", area="lounge", domain="light")


def _a_real_lounge(house: FakeHouse) -> None:
    for light in (*BULBS[3:], *BESIDE):
        house.add_entity(make_entity(light, area="lounge", platform="hue"))
    for group, members in ((LEFT, BULBS[:5]), (RIGHT, BULBS[4:])):  # they share one bulb
        entity = make_entity(group, area="lounge", platform="group")
        house.add_entity(entity, "on", entity_id=[*members])
    for light in LIGHTS:
        house.set_state(light, "on")
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOff", candidates=tuple(ROOM))
    house.script_sentence(SENTENCE, heard)


def _lounge_node_capped_at(own: int) -> ClientsDocument:
    def capped(entry: ClientEntry) -> ClientEntry:
        if entry.client.client_id != "lounge-node":
            return entry
        key_alone = replace(entry.client.key_alone, max_entities=own)
        return ClientEntry(replace(entry.client, key_alone=key_alone), entry.keys)

    document = elm_clients()
    return replace(document, entries=tuple(capped(entry) for entry in document.entries))


def _switched(cottage: Cottage) -> list[tuple[str, EntityId]]:
    calls = cottage.house.service_calls
    return sorted(
        (call.service.dotted, entity_id) for call in calls for entity_id in call.entity_ids
    )


HOW_IT_IS_ASKED: dict[str, tuple[str, dict[str, Any]]] = {
    "said to the speaker": ("handle_utterance", {"text": SENTENCE, "idempotency_key": "turn-1"}),
    "described by a model": ("act", ROOM_OFF),
    "written out by a model": ("act", act("turn_off", ids=ROOM)),
}
BY_DESCRIPTION = [how for how in HOW_IT_IS_ASKED if how != "written out by a model"]


async def _yes(cottage: Cottage, tool: str, arguments: dict[str, Any], asked: Answer) -> Answer:
    return await cottage.call(LOUNGE_NODE_KEY, tool, arguments, state=asked.state, confirm=True)


# ------------------------------------------------------------- the default: asked, then done


@pytest.mark.parametrize("how", BY_DESCRIPTION)
async def test_the_speaker_asks_about_eleven_lights_a_yes_darkens_the_room_and_one_undo_relights_it(
    how: str,
) -> None:
    tool, arguments = HOW_IT_IS_ASKED[how]
    async with open_cottage(_a_real_lounge) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        assert asked.outcome == ASKED
        assert asked.envelope["say"] == ELEVEN_AT_ONCE
        assert asked.detail["kind"] == "soft"
        assert cottage.house.service_calls == []  # nothing runs on the question

        done = await _yes(cottage, tool, arguments, asked)

        assert done.outcome == ("ok", None)
        assert done.detail["changed"] == LIGHTS
        assert {cottage.state_of(light) for light in LIGHTS} == {"off"}  # it really happened
        assert _switched(cottage) == [("light.turn_off", light) for light in LIGHTS]  # ONCE each
        question, approval = cottage.records(AuditKind.DECISION)
        assert (question.outcome, question.tier, question.entity_count) == (
            DecisionOutcome.NEEDS_CONFIRMATION,
            Tier.KEY_ALONE,
            11,
        )
        assert (approval.outcome, approval.tier, approval.policy_hash) == (
            DecisionOutcome.APPROVED,
            Tier.KEY_ALONE,
            question.policy_hash,
        )
        assert cottage.records(AuditKind.EXECUTION)[-1].challenge_id is not None  # a soft yes

        undo = {"idempotency_key": "undo-1"}
        again = await cottage.call(LOUNGE_NODE_KEY, "undo", undo)  # eleven things, once more
        undone = await _yes(cottage, "undo", undo, again)

        assert (again.outcome, again.envelope["say"]) == (ASKED, ELEVEN_AT_ONCE)
        assert undone.outcome == ("ok", None)
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}


async def test_a_no_and_a_yes_that_comes_too_late_leave_every_light_as_it_was() -> None:
    async with open_cottage(_a_real_lounge) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF)
        declined = await cottage.call(
            LOUNGE_NODE_KEY, "act", ROOM_OFF, state=asked.state, confirm=False
        )
        later = act("turn_off", "turn-2", area="lounge", domain="light")
        asked_again = await cottage.call(LOUNGE_NODE_KEY, "act", later)
        await cottage.clock.advance(46.0)  # a person has 45 seconds
        too_late = await _yes(cottage, "act", later, asked_again)

        assert declined.outcome == ("refused", "confirmation_declined")
        assert too_late.outcome == ("refused", "challenge_expired")
        assert cottage.house.service_calls == []
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}


async def test_the_yes_for_the_lounge_cannot_be_spent_on_anything_else() -> None:
    async with open_cottage(_a_real_lounge) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF)

        other = act("turn_on", area="lounge", domain="light")
        spent = await cottage.call(LOUNGE_NODE_KEY, "act", other, state=asked.state, confirm=True)

        # The sealed state is bound to the arguments: turned away before any use case is asked.
        assert (spent.error_code, spent.http_status, spent.envelope) == (-32602, 400, {})
        assert cottage.house.service_calls == []
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}


async def test_thirteen_written_ids_are_over_the_cap_of_twelve_and_nobody_is_asked() -> None:
    tool, arguments = HOW_IT_IS_ASKED["written out by a model"]
    async with open_cottage(_a_real_lounge) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        assert (answer.outcome, answer.detail) == (("refused", "too_many_targets"), {"limit": 12})
        assert cottage.house.service_calls == []
        assert cottage.records(AuditKind.CHALLENGE) == []


async def test_a_session_the_server_holds_as_tainted_is_refused_before_anything_is_asked() -> None:
    async with open_cottage(_a_real_lounge) as cottage:
        tainted = turn(tainted=True, sources=["web"])

        answer = await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF, claims=tainted)

        assert answer.outcome == ("refused", "tainted_session")
        assert answer.state is None
        assert cottage.records(AuditKind.CHALLENGE) == []  # no question was ever opened
        assert cottage.house.service_calls == []


async def test_a_speaker_that_has_a_button_still_wants_it_pressed_for_many_lights() -> None:
    def seven_kitchen_lights(house: FakeHouse) -> None:
        for number in range(1, 5):
            light = make_entity(f"light.kitchen_spot_{number}", area="kitchen", platform="hue")
            house.add_entity(light)

    async with open_cottage(seven_kitchen_lights) as cottage:
        lights_on = act("turn_on", domain="light")
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", lights_on)
        said_yes = cottage.begin(
            cottage.call(KITCHEN_NODE_KEY, "act", lights_on, state=answer.state, confirm=True)
        )
        still_waiting = await cottage.finish(said_yes, after_s=LONG_POLL_S)  # nobody pressed

        assert answer.outcome == WITNESS_REQUIRED
        assert answer.envelope["say"] == (
            "Press the confirm button to turn on 7 things in the Kitchen."
        )
        assert still_waiting.outcome == WITNESS_REQUIRED  # a yes never stands in for the press
        assert cottage.house.service_calls == []


# ------------------------------------------------- what a yes never opens, and what it is told


def _with_a_labelled_lamp(house: FakeHouse) -> None:
    _a_real_lounge(house)
    lamp = make_entity(ALARM_LAMP, area="lounge", platform="hue", labels=("haso_witness",))
    house.add_entity(lamp, "on")


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(act("turn_off", ids=[ALARM_LAMP]), id="a lamp labelled haso_witness"),
        pytest.param(ROOM_OFF, id="the room, with that lamp in it"),
        pytest.param(act("close", ids=[Elm.lounge_blind]), id="a blind: a witness-tier service"),
    ],
)
async def test_what_always_needs_a_button_is_never_asked_about_and_says_none_is_set_up(
    arguments: dict[str, Any],
) -> None:
    async with open_cottage(_with_a_labelled_lamp) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, "act", arguments)

        assert answer.outcome == WITNESS_UNAVAILABLE
        assert answer.envelope["say"] == NONE_SET_UP
        assert answer.state is None and cottage.records(AuditKind.CHALLENGE) == []
        assert cottage.house.service_calls == []


@pytest.mark.parametrize("how", BY_DESCRIPTION)
async def test_an_owner_who_says_refuse_gets_a_sentence_that_says_how_many_would_do(
    how: str,
) -> None:
    tool, arguments = HOW_IT_IS_ASKED[how]
    async with open_cottage(_a_real_lounge, policy=REFUSING) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        assert answer.outcome == WITNESS_UNAVAILABLE
        assert answer.envelope["say"] == (
            "That's 11 things at once. From here I can do up to 6 at a time."
        )
        assert cottage.house.service_calls == []
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}
        (decision,) = cottage.records(AuditKind.DECISION)
        assert (decision.tier, decision.entity_count) == (Tier.WITNESS, 11)
        assert len(decision.entity_ids) == 13  # as asked for; eleven were COUNTED


# ---------------------------------------------------------------- the owner raised the cap


@pytest.mark.parametrize("asked", list(HOW_IT_IS_ASKED))
async def test_once_the_owner_raised_the_cap_the_room_goes_dark_on_the_key_each_light_called_once(
    asked: str,
) -> None:
    tool, arguments = HOW_IT_IS_ASKED[asked]
    async with open_cottage(_a_real_lounge, policy=ROOMY) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        assert answer.outcome == ("ok", None)
        assert answer.detail["changed"] == LIGHTS
        assert {cottage.state_of(light) for light in LIGHTS} == {"off"}  # it really happened
        assert _switched(cottage) == [("light.turn_off", light) for light in LIGHTS]  # ONCE each
        (decision,) = cottage.records(AuditKind.DECISION)
        assert (decision.tier, decision.entity_count) == (Tier.KEY_ALONE, 11)
        assert cottage.records(AuditKind.EXECUTION)[-1].entity_ids == tuple(LIGHTS)


async def test_the_whole_room_is_put_back_by_one_undo() -> None:
    async with open_cottage(_a_real_lounge, policy=ROOMY) as cottage:
        await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF)

        undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

        assert undone.outcome == ("ok", None)
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}


def _a_crowded_lounge(house: FakeHouse) -> None:
    """The real lounge and six more spots: seventeen lights, over both caps."""
    _a_real_lounge(house)
    for number in range(7, 13):
        house.add_entity(make_entity(f"light.lounge_spot_{number}", area="lounge", platform="hue"))


@pytest.mark.parametrize(("policy", "limit"), [(elm_policy(), 12), (ROOMY, 16)])
async def test_too_many_names_the_cap_in_force(policy: PolicyDocument, limit: int) -> None:
    # The room the key reaches: lights beyond it would be `no_match`, before anything is counted.
    async with open_cottage(_a_crowded_lounge, policy=policy) as cottage:
        house = await cottage.call(
            LOUNGE_NODE_KEY, "act", act("turn_off", area="lounge", domain="light")
        )

        assert house.outcome == ("refused", "too_many_targets")
        assert house.detail == {"limit": limit}  # never how many matched
        assert cottage.house.service_calls == []


async def test_a_speaker_the_owner_trusts_less_is_asked_from_its_own_lower_cap_on() -> None:
    # Ten is above the default of six and below this policy's sixteen: the file loads, and lowers.
    clients = _lounge_node_capped_at(10)
    async with open_cottage(_a_real_lounge, clients, policy=ROOMY) as cottage:
        room = await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF)
        ten = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_off", "ten", ids=LIGHTS[:10]))

        assert (room.outcome, room.envelope["say"]) == (ASKED, ELEVEN_AT_ONCE)  # over ITS ten
        assert ten.outcome == ("ok", None)
        assert len(cottage.house.service_calls) == 10


async def test_a_clients_file_that_raises_a_cap_over_the_policys_never_comes_into_force() -> None:
    async with open_cottage(_a_real_lounge) as cottage:
        await cottage.edit_clients(replace(_lounge_node_capped_at(16), serial=4))

        room = await cottage.call(LOUNGE_NODE_KEY, "act", ROOM_OFF)

        assert room.outcome == ASKED  # eleven is still over six: the cap was NOT raised
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}
        # Refused AT THE LOAD, as a whole: the file of before is still the one in force.
        assert len(cottage.telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)) == 1
        loaded = [r.serial for r in cottage.records(AuditKind.CONFIG) if r.event is CLIENTS_LOADED]
        assert loaded == [3]


# ------------------------------------------------- a tool that can do nothing is not listed


async def _tools(cottage: Cottage) -> list[str]:
    listed = await cottage.rpc(KITCHEN_NODE_KEY, "tools/list", {})
    return [tool["name"] for tool in listed.result["tools"]]


async def test_run_routine_is_listed_when_the_policy_has_a_routine_and_not_when_it_has_none() -> (
    None
):
    async with open_cottage() as elm, open_cottage(policy=NO_ROUTINES) as bare:
        with_routines, without = await _tools(elm), await _tools(bare)
        invented = await bare.call(
            KITCHEN_NODE_KEY, "run_routine", {"routine": "movie_night", "idempotency_key": "r-1"}
        )

        assert "run_routine" in with_routines
        assert without == [name for name in with_routines if name != "run_routine"]
        assert (invented.error_code, invented.envelope) == (-32602, {})  # as any unknown tool
        assert bare.records(AuditKind.DECISION) == []


async def test_the_server_names_the_routines_of_its_policy_where_run_routine_is_listed() -> None:
    # Handed on by the composition root: a model learns from the server which routines this
    # house has, and the owner's line on each, in the order of policy.yaml.
    async with open_cottage() as elm:
        listed = await elm.rpc(KITCHEN_NODE_KEY, "tools/list", {})

    described = {tool["name"]: tool["description"] for tool in listed.result["tools"]}
    assert described["run_routine"].endswith(
        " Routines: goodnight (lights out in every room and the heating turned down);"
        " welcome_home; restart_home_assistant; fountain_off [15-1440 min] (the garden fountain"
        " off for the minutes given, or with none until the morning)."
    )
    assert "offline" not in described["run_routine"], "a routine's question is asked, not listed"
