"""Agent scenes through the real server: "save this as date night", and "date night" later.

A scene is kept by the server itself (here the in-memory stand-in for its scenes file), always after
a yes, and running one is `act` on each of its lights under the real engine: what a light could
not be told directly, the scene cannot do either. Elm Cottage's lounge is lit as a person might
leave it: the lamp a dim dark orange, the ceiling at 60 percent, the shelf off.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    EntityId,
    LabelId,
    PolicyDocument,
)
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    elm_policy,
)
from tests.e2e.harness import Answer, Cottage, open_cottage, turn

LAMP, CEILING, SHELF = (
    EntityId("light.lounge_lamp"),
    EntityId("light.lounge_ceiling"),
    EntityId("light.lounge_shelf"),
)
KITCHEN_LIGHTS = (
    EntityId("light.kitchen_ceiling"),
    EntityId("light.kitchen_counter"),
    EntityId("light.kitchen_table"),
)
DARK_ORANGE = [255, 140, 0]


def lounge_as_left(house: FakeHouse) -> None:
    house.set_state(LAMP, "on", brightness=77, color_mode="xy", rgb_color=DARK_ORANGE)
    house.set_state(CEILING, "on", brightness=153, color_mode="brightness")


def everything_off(cottage: Cottage) -> None:
    for light in (LAMP, CEILING, SHELF):
        cottage.house.set_state(light, "off")


async def save(
    cottage: Cottage,
    name: str,
    *,
    key: str = LOUNGE_NODE_KEY,
    area: str | None = None,
    claims: dict[str, Any] | None = None,
    answer: bool = True,
) -> tuple[Answer, Answer]:
    """Ask to save, then answer the question: the question and the final answer."""
    arguments = {"name": name} | ({} if area is None else {"area": area})
    asked = await cottage.call(key, "save_scene", arguments, claims=claims)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required"), asked.message
    done = await cottage.call(
        key, "save_scene", arguments, claims=claims, state=asked.state, confirm=answer
    )
    return asked, done


def said(text: str, key: str = "turn-2") -> dict[str, Any]:
    """The arguments of a `handle_utterance` call."""
    return {"text": text, "idempotency_key": key}


async def description_of_run_scene(cottage: Cottage, key: str) -> str:
    listed = await cottage.rpc(key, "tools/list", {})
    tools = {tool["name"]: tool for tool in listed.result["tools"]}
    return tools["run_scene"]["description"]


def attributes(cottage: Cottage, entity_id: EntityId) -> dict[str, Any]:
    state = cottage.house.state_of(entity_id)
    assert state is not None
    return dict(state.attributes)


def relabel(cottage: Cottage, entity_id: EntityId, label: str) -> None:
    entity = next(e for e in cottage.house.registries().entities if e.entity_id == entity_id)
    cottage.house.update_entity(replace(entity, labels=frozenset({LabelId(label)})))


# ------------------------------------------------------------------------------------------------
# Saving: always after a yes, the lights of one room as they are, under a name a person says.
# ------------------------------------------------------------------------------------------------


async def test_a_scene_is_kept_after_a_yes_and_its_name_sets_the_lights_so_again() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        asked, done = await save(cottage, "Date Night!")

        assert asked.envelope["say"] == "Shall I save the Lounge as Date Night?"
        assert done.outcome == ("ok", None)
        assert done.envelope["say"] == "Saved."
        assert done.detail == {"scene": "Date Night", "lights": 3, "replaced": False}
        (kept,) = cottage.scene_store.scenes
        assert (kept.name, kept.area, kept.saved_by) == ("Date Night", "lounge", "lounge-node")
        everything_off(cottage)

        ran = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("date night"))

        assert ran.outcome == ("ok", None)
        assert ran.detail["scene"] == "Date Night"
        assert "intent" not in ran.detail
        assert cottage.state_of(SHELF) == "off"
        assert attributes(cottage, LAMP)["rgb_color"] == DARK_ORANGE
        assert attributes(cottage, LAMP)["brightness"] == 76  # 30 percent, as it was kept
        assert attributes(cottage, CEILING)["brightness"] == 153


async def test_the_model_runs_a_scene_by_its_name_in_any_case_and_spacing() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)

        ran = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "DATE  NIGHT", "idempotency_key": "turn-3"}
        )

        assert ran.outcome == ("ok", None)
        assert sorted(ran.detail["changed"]) == sorted([CEILING, LAMP, SHELF])
        assert cottage.state_of(LAMP) == "on"


async def test_every_save_asks_even_after_a_wake_word_and_a_no_keeps_nothing() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        _, done = await save(cottage, "date night", answer=False)

        assert done.outcome == ("refused", "confirmation_declined")
        assert cottage.scene_store.scenes == ()
        declined = cottage.records(AuditKind.CHALLENGE)[-1]
        assert (declined.event, declined.tool) == (AuditEvent.DECLINED, "save_scene")


async def test_a_tainted_session_can_neither_save_a_scene_nor_be_asked_about_one() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        tainted = turn("lounge-s1", tainted=True, sources=["web"])

        refused = await cottage.call(
            LOUNGE_NODE_KEY, "save_scene", {"name": "date night"}, claims=tainted
        )

        assert refused.outcome == ("refused", "tainted_session")
        assert not cottage.records(AuditKind.CHALLENGE), "nobody was asked"
        assert cottage.scene_store.scenes == ()


async def test_a_session_tainted_while_the_person_thought_keeps_nothing() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        arguments = {"name": "date night"}
        asked = await cottage.call(LOUNGE_NODE_KEY, "save_scene", arguments)
        tainted = turn(tainted=True, sources=["web"])

        done = await cottage.call(
            LOUNGE_NODE_KEY,
            "save_scene",
            arguments,
            claims=tainted,
            state=asked.state,
            confirm=True,
        )

        assert done.outcome == ("refused", "tainted_session")
        assert cottage.scene_store.scenes == ()


@pytest.mark.parametrize(
    "name",
    [
        "goodnight",
        "Good night",
        "time for bed",
        "Welcome home!",
        "good night please",
    ],
)
async def test_a_name_a_routine_is_said_by_is_taken(name: str) -> None:
    async with open_cottage(lounge_as_left) as cottage:
        refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": name})

        assert refused.outcome == ("refused", "name_taken")
        assert refused.envelope["say"] == "That name is taken. Choose another."


async def test_a_name_that_a_routine_is_said_by_with_a_length_in_it_is_taken_too() -> None:
    # Or "stop the fountain for an hour" would name a scene, and never reach the routine again.
    policy = elm_policy()
    fountain = policy.routines[-1]
    assert fountain.length is not None
    length = replace(fountain.length, phrases=("stop the fountain for {length}",))
    routines = (*policy.routines[:-1], replace(fountain, length=length))
    async with open_cottage(lounge_as_left, policy=replace(policy, routines=routines)) as cottage:
        for taken in ("stop the fountain for two hours", "Stop the fountain for 90 minutes!"):
            refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": taken})
            assert refused.outcome == ("refused", "name_taken"), taken


@pytest.mark.parametrize("name", ["!!!", "1234", "a b c d e f g", "\N{CRESCENT MOON}", "x" * 41])
async def test_a_name_that_is_no_phrase_a_person_says_is_refused(name: str) -> None:
    async with open_cottage(lounge_as_left) as cottage:
        refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": name})

        assert refused.outcome == ("refused", "invalid_arguments")
        assert cottage.scene_store.scenes == ()


async def test_a_name_is_kept_as_the_phrase_a_person_says() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        asked = await cottage.call(
            LOUNGE_NODE_KEY, "save_scene", {"name": "lamp: on \N{CRESCENT MOON}"}
        )

        assert asked.envelope["say"] == "Shall I save the Lounge as lamp on?"


async def test_a_name_in_use_is_replaced_only_after_the_question_says_so() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        (first,) = cottage.scene_store.scenes
        cottage.house.set_state(SHELF, "on", brightness=25, color_mode="hs", rgb_color=[255, 0, 0])

        asked, done = await save(cottage, "Date night")

        assert asked.envelope["say"] == "Shall I replace Date night with the Lounge as it is now?"
        assert done.detail == {"scene": "Date night", "lights": 3, "replaced": True}
        (kept,) = cottage.scene_store.scenes
        assert kept.scene_id == first.scene_id
        assert next(
            light for light in kept.lights if light.light.unique_id == "elm-lounge-shelf"
        ).on
        events = [record.event for record in cottage.records(AuditKind.SCENE)]
        assert events == [AuditEvent.SAVED, AuditEvent.REPLACED]


async def test_an_area_may_be_named_and_one_outside_reach_reads_as_absent() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        foreign = await cottage.call(
            LOUNGE_NODE_KEY, "save_scene", {"name": "cooking", "area": "kitchen"}
        )
        absent = await cottage.call(
            LOUNGE_NODE_KEY, "save_scene", {"name": "cooking", "area": "attic"}
        )
        asked = await cottage.call(
            KITCHEN_NODE_KEY, "save_scene", {"name": "evening", "area": "living room"}
        )

        assert foreign.message == absent.message
        assert foreign.outcome == ("miss", "no_match")
        assert asked.envelope["say"] == "Shall I save the Lounge as evening?"


async def test_a_room_with_more_lights_than_a_key_moves_alone_is_not_kept() -> None:
    policy = replace(elm_policy(), limits=replace(elm_policy().limits, key_alone_max_entities=2))
    async with open_cottage(lounge_as_left, policy=policy) as cottage:
        refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "date night"})

        assert refused.outcome == ("refused", "too_many_targets")
        assert refused.envelope["say"] == "That's more lights than one scene may keep, which is 2."
        assert refused.detail == {"limit": 2}


async def test_the_house_keeps_no_more_scenes_than_policy_allows() -> None:
    policy: PolicyDocument = replace(elm_policy(), max_agent_scenes=1)
    async with open_cottage(lounge_as_left, policy=policy) as cottage:
        await save(cottage, "date night")

        refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "reading"})
        _, replaced = await save(cottage, "date night")

        assert refused.outcome == ("refused", "too_many_scenes")
        assert replaced.detail["replaced"] is True, "the scene of a name in use is no new one"


async def test_lights_that_do_not_answer_are_not_kept_and_none_at_all_is_unavailable() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        cottage.house.set_state(SHELF, "unavailable")
        _, done = await save(cottage, "date night")
        for light in (LAMP, CEILING):
            cottage.house.set_state(light, "unknown")

        none = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "reading"})

        assert done.detail["lights"] == 2
        assert none.outcome == ("unavailable", "house_unavailable")


async def test_a_white_is_kept_inside_its_clamp() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        cottage.house.set_state(LAMP, "on", color_mode="color_temp", color_temp_kelvin=9000)

        await save(cottage, "bright")

        (kept,) = cottage.scene_store.scenes
        lamp = next(light for light in kept.lights if light.light.unique_id == "elm-lounge-lamp")
        assert lamp.look is not None
        assert lamp.look.color_temp == 6500.0, "elm.white keeps a white between 2200 and 6500"


# ------------------------------------------------------------------------------------------------
# Running: `act` on each light, under the same rules. A scene cannot do more than its lights.
# ------------------------------------------------------------------------------------------------


async def test_a_light_labelled_for_the_button_keeps_the_whole_scene_behind_it() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        relabel(cottage, LAMP, "haso_witness")
        await cottage.clock.advance(1.0)  # the mirror loads the house again

        refused = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-4"}
        )

        assert refused.outcome == ("refused", "witness_unavailable")
        assert refused.envelope["say"] == (
            "That one always needs a confirm button, and none is set up for this speaker."
        )


async def test_a_light_that_became_never_refuses_the_scene_and_names_nothing() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        relabel(cottage, CEILING, "critical_power")
        await cottage.clock.advance(1.0)
        everything_off(cottage)

        refused = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-4"}
        )

        assert refused.outcome == ("refused", "never_tier")
        assert "blocked" not in refused.detail
        assert cottage.state_of(LAMP) == "off", "nothing ran"


async def test_from_another_room_a_scene_needs_what_its_lights_need_there() -> None:
    # The kitchen node's witness scope holds the lounge: the lounge's lights need its button.
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)
        arguments = {"scene": "date night", "idempotency_key": "turn-5"}

        asked = await cottage.call(KITCHEN_NODE_KEY, "run_scene", arguments)
        done = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, arguments, asked.state, Elm.kitchen_button, tool="run_scene"
        )

        assert asked.outcome == ("needs_confirmation", "witness_required")
        assert asked.envelope["say"] == "Press the confirm button to set 3 things in the Lounge."
        assert done.outcome == ("ok", None)
        assert cottage.state_of(LAMP) == "on"


async def test_a_scene_of_lights_out_of_reach_is_unseen_and_reads_as_absent() -> None:
    # The lounge node reaches its own room and nothing else: the kitchen's scene is not for it.
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "cooking time", key=KITCHEN_NODE_KEY)
        arguments = {"scene": "cooking time", "idempotency_key": "turn-6"}

        foreign = await cottage.call(LOUNGE_NODE_KEY, "run_scene", arguments)
        unknown = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "no such scene", "idempotency_key": "turn-6"}
        )
        spoken = await cottage.call(
            LOUNGE_NODE_KEY, "handle_utterance", said("cooking time", "turn-7")
        )
        theirs = await description_of_run_scene(cottage, LOUNGE_NODE_KEY)
        ours = await description_of_run_scene(cottage, KITCHEN_NODE_KEY)

        assert foreign.message == unknown.message
        assert foreign.outcome == ("miss", "no_match")
        assert spoken.outcome == ("miss", "not_recognised"), "it went on to Home Assistant"
        assert "cooking time" not in theirs
        assert ours.endswith('Scenes: "cooking time".')
        assert all(cottage.state_of(light) == "off" for light in KITCHEN_LIGHTS)


async def test_a_scene_some_of_whose_lights_are_gone_runs_the_rest_and_says_so() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)
        cottage.house.remove(SHELF)
        await cottage.clock.advance(1.0)

        ran = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-8"}
        )

        assert ran.outcome == ("ok", None)
        assert ran.envelope["say"] == "Done, but 1 of those lights isn't there any more."
        assert ran.detail["gone"] == 1
        assert cottage.state_of(LAMP) == "on"


async def test_a_sentence_after_a_wake_word_runs_a_scene_in_a_tainted_session_as_planned() -> None:
    # As any sentence the house planned: the words went from the speech to text to the server.
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)
        tainted = turn(tainted=True, sources=["web"])
        unattended = turn(tainted=True, sources=["web"], wake_word=False)

        refused = await cottage.call(
            LOUNGE_NODE_KEY,
            "handle_utterance",
            said("date night", "turn-9"),
            claims=unattended,
        )
        ran = await cottage.call(
            LOUNGE_NODE_KEY,
            "handle_utterance",
            said("date night", "turn-10"),
            claims=tainted,
        )
        model = await cottage.call(
            LOUNGE_NODE_KEY,
            "run_scene",
            {"scene": "date night", "idempotency_key": "turn-11"},
            claims=tainted,
        )

        assert refused.outcome == ("refused", "tainted_session")
        assert ran.outcome == ("ok", None)
        assert model.outcome == ("refused", "tainted_session")


async def test_a_dry_run_of_a_scene_says_what_would_change_and_runs_nothing() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)
        dry = {"scene": "date night", "idempotency_key": "turn-12", "dry_run": True}

        answer = await cottage.call(LOUNGE_NODE_KEY, "run_scene", dry)

        assert answer.outcome == ("ok", None)
        assert answer.detail["dry_run"] is True
        assert answer.detail["scene"] == "date night"
        assert sorted(answer.detail["would_change"]) == sorted([CEILING, LAMP, SHELF])
        assert cottage.state_of(LAMP) == "off"


async def test_a_routine_is_named_before_a_scene_of_the_same_name() -> None:
    # A scene of a name a routine took later (save refuses it, a hand edit does not).
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "lights low")
        (kept,) = cottage.scene_store.scenes
        cottage.scene_store.edit([replace(kept, name="Good night")])
        await cottage.clock.advance(5.0)

        answer = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("good night"))

        assert answer.envelope["say"] == "Good night."
        assert answer.detail == {"routine": "goodnight", "replayed": False}


async def test_a_scene_deleted_from_the_command_line_stops_within_five_seconds() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        everything_off(cottage)
        cottage.scene_store.edit(())  # what `haso-mcp scenes delete` leaves behind

        await cottage.clock.advance(5.0)
        gone = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-13"}
        )

        assert gone.outcome == ("miss", "no_match")
        assert not (await description_of_run_scene(cottage, LOUNGE_NODE_KEY)).count("date night")


# ------------------------------------------------------------------------------------------------
# What is left behind: a scene by its id, never by its name; and nothing when policy keeps none.
# ------------------------------------------------------------------------------------------------


async def test_the_trail_names_a_scene_by_its_id_and_never_by_what_it_was_called() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "Starlight Supper")
        await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("starlight supper", "turn-14"))

        (saved,) = cottage.records(AuditKind.SCENE)
        decision = cottage.records(AuditKind.DECISION)[-1]
        assert saved.scene_id == decision.scene_id == cottage.scene_store.scenes[0].scene_id
        assert (saved.client_id, saved.entity_count) == ("lounge-node", 3)
        assert sorted(saved.entity_ids) == sorted([CEILING, LAMP, SHELF])
        lines = " ".join(str(record.to_wire()) for record in cottage.audit.records)
        assert "starlight" not in lines.casefold()


async def test_a_scene_that_could_not_be_run_leaves_no_trace_of_its_name_either() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "Starlight Supper", key=KITCHEN_NODE_KEY)

        # Another room's scene is not this speaker's to run, so the sentence goes on as any does.
        elsewhere = await cottage.call(
            LOUNGE_NODE_KEY, "handle_utterance", said("starlight supper", "turn-15")
        )
        cottage.link.disconnect()
        await cottage.clock.settle()
        away = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", said("starlight supper", "turn-16")
        )

        assert elsewhere.outcome == ("miss", "not_recognised")
        assert away.outcome == ("unavailable", "house_not_synced")
        calls = [
            (record.text, record.text_digest)
            for record in cottage.records(AuditKind.TOOL_CALL)
            if record.tool == "handle_utterance"
        ]
        assert calls == [(None, None)] * 2, "a digest of a name can be guessed"


async def test_with_no_agent_scenes_in_policy_neither_tool_exists() -> None:
    async with open_cottage(policy=replace(elm_policy(), max_agent_scenes=None)) as cottage:
        listed = await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {})
        called = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "date night"})

        names = {tool["name"] for tool in listed.result["tools"]}
        assert not names & {"run_scene", "save_scene"}
        assert called.error_code == -32602


async def test_the_description_names_each_scene_a_caller_may_see_in_quotes() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        before = await description_of_run_scene(cottage, LOUNGE_NODE_KEY)
        await save(cottage, "date night")
        await save(cottage, "reading")

        after = await description_of_run_scene(cottage, LOUNGE_NODE_KEY)

        assert "Scenes:" not in before
        assert after == f'{before} Scenes: "date night"; "reading".'
