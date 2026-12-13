"""Around a scene: what a yes is bound to, the names a node spells, and what an operator is told.

A yes keeps the lights the question was about and nothing else; a scene's name joins the names a
node's speech to text is given, for the keys that may see it; `policy_explain` explains a sentence
that names a scene as the fast path plans it.
"""

from __future__ import annotations

from haso_house.domain import EntityId
from haso_house.ports import LogEvent
from haso_house.testing import KITCHEN_NODE_KEY, LAPTOP_KEY, LOUNGE_NODE_KEY, make_entity
from tests.e2e.harness import OPERATOR, Answer, Cottage, open_cottage
from tests.e2e.test_agent_scenes import LAMP, lounge_as_left, save

VOCABULARY = "house://vocabulary"
NAME = {"name": "date night"}


async def ask(cottage: Cottage, key: str = LOUNGE_NODE_KEY) -> Answer:
    asked = await cottage.call(key, "save_scene", NAME)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required"), asked.message
    return asked


async def answer(cottage: Cottage, asked: Answer, key: str = LOUNGE_NODE_KEY) -> Answer:
    return await cottage.call(key, "save_scene", NAME, state=asked.state, confirm=True)


async def test_a_yes_keeps_the_lights_as_they_are_at_that_moment() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        asked = await ask(cottage)
        cottage.house.set_state(LAMP, "on", brightness=255, color_mode="xy", rgb_color=[0, 0, 255])

        done = await answer(cottage, asked)

        assert done.outcome == ("ok", None)
        (kept,) = cottage.scene_store.scenes
        lamp = next(light for light in kept.lights if light.light.unique_id == "elm-lounge-lamp")
        assert lamp.look is not None
        assert lamp.look.color == (0, 0, 255)


async def test_a_light_that_came_into_the_room_meanwhile_is_no_yes_to_keep_it() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        asked = await ask(cottage)
        cottage.house.appear(make_entity("light.lounge_spot", area="lounge", platform="hue"), "on")
        await cottage.clock.advance(1.0)

        done = await answer(cottage, asked)

        assert done.outcome == ("refused", "policy_changed")
        assert cottage.scene_store.scenes == ()


async def test_a_scene_deleted_after_the_question_said_replace_is_no_yes_for_a_new_one() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        asked = await ask(cottage)
        assert asked.envelope["say"].startswith("Shall I replace")
        cottage.scene_store.edit(())
        await cottage.clock.advance(5.0)

        done = await answer(cottage, asked)

        assert done.outcome == ("refused", "policy_changed")
        assert cottage.scene_store.scenes == ()


async def test_a_second_question_cancels_the_first_and_its_yes_is_unknown() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        first = await ask(cottage)
        await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "reading"})

        late = await answer(cottage, first)

        assert late.outcome == ("refused", "challenge_unknown")
        assert cottage.scene_store.scenes == ()


async def test_a_file_that_cannot_be_written_keeps_nothing_and_says_so() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        asked = await ask(cottage)
        cottage.scene_store.failing = True

        done = await answer(cottage, asked)

        assert done.outcome == ("unavailable", "store_unavailable")
        assert done.envelope["say"] == "I can't keep that right now. Please try again shortly."
        (failed,) = cottage.telemetry.events_named(LogEvent.SCENES_STORE_FAILED)
        assert failed.fields == {"operation": "put", "error_type": "SceneStoreError"}


async def test_a_scenes_name_is_spelt_by_the_nodes_that_may_see_it_and_no_other() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        await save(cottage, "cooking time", key=KITCHEN_NODE_KEY, area="kitchen")

        lounge = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)
        kitchen = await cottage.read(KITCHEN_NODE_KEY, VOCABULARY)

        heard = lounge.result["contents"][0]["text"].split("\n")
        kitchen_heard = kitchen.result["contents"][0]["text"].split("\n")
        last_routine = heard.index("restart home assistant")
        assert heard[last_routine + 1] == "date night", "after the routines"
        assert "cooking time" not in heard, "the kitchen's lights are not the lounge key's"
        assert {"date night", "cooking time"} <= set(kitchen_heard)


async def test_an_operator_is_told_a_sentence_that_names_a_scene_runs_it() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")

        explained = await cottage.call(
            LAPTOP_KEY,
            "policy_explain",
            {"client": "lounge-node", "utterance": "Date night."},
            mount=OPERATOR,
        )
        unseen = await cottage.call(
            LAPTOP_KEY,
            "policy_explain",
            {"client": "lounge-node", "utterance": "cooking time"},
            mount=OPERATOR,
        )

        assert explained.outcome == ("ok", None)
        assert (explained.detail["scene"], explained.detail["outcome"]) == (
            "date night",
            "approved",
        )
        assert "intent" not in explained.detail
        assert sorted(explained.detail["services"]) == ["light.turn_off", "light.turn_on"]
        assert unseen.outcome == ("miss", "not_recognised")


async def test_a_scene_none_of_whose_lights_is_left_is_no_name_to_anybody() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        for light in ("light.lounge_lamp", "light.lounge_ceiling", "light.lounge_shelf"):
            cottage.house.remove(EntityId(light))
        await cottage.clock.advance(1.0)

        explained = await cottage.call(
            LAPTOP_KEY,
            "policy_explain",
            {"client": "lounge-node", "utterance": "date night"},
            mount=OPERATOR,
        )
        ran = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-1"}
        )

        assert explained.outcome == ("miss", "not_recognised"), "asked of Home Assistant instead"
        assert ran.outcome == ("miss", "no_match")


async def test_a_scenes_run_is_not_undone_since_each_light_went_to_a_look_of_its_own() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-1"}
        )

        undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "turn-2"})

        assert undone.outcome == ("refused", "not_undoable")
