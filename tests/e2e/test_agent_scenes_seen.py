"""Who sees an agent scene, and who may replace one: a key that may read every light of it.

A scene a key may not see is no name to it: not in `run_scene`'s description or its vocabulary, not
taken from Home Assistant on the fast path, and not replaced by a save of its name, which is only
told the name is taken. What a save keeps of a room is its lights, never a group of them, and an
area name two areas answer to names no room to keep.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import (
    AgentScene,
    Area,
    AreaId,
    AuditKind,
    AuditRecord,
    ClientId,
    EntityId,
    EntityRef,
    Recognition,
    RecognitionSource,
    SceneId,
    SceneLight,
)
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    make_entity,
)
from tests.e2e.harness import Cottage, open_cottage
from tests.e2e.test_agent_scenes import (
    KITCHEN_LIGHTS,
    SHELF,
    description_of_run_scene,
    lounge_as_left,
    said,
    save,
)

TAKEN = "That name is taken. Choose another."
BEDROOM_LAMP = EntityId("light.bedroom_lamp")


def entity_ref(cottage: Cottage, entity_id: EntityId) -> EntityRef:
    return next(e.ref for e in cottage.house.registries().entities if e.entity_id == entity_id)


async def vocabulary_of(cottage: Cottage, key: str) -> list[str]:
    read = await cottage.read(key, "house://vocabulary")
    return read.result["contents"][0]["text"].split("\n")


def questions_to(cottage: Cottage, client: str) -> list[AuditRecord]:
    return [r for r in cottage.records(AuditKind.CHALLENGE) if r.client_id == ClientId(client)]


# ------------------------------------------------------------------------------------------------
# Replacing: only a scene the key may see, or one that sets nothing any more.
# ------------------------------------------------------------------------------------------------


async def test_a_scene_another_room_keeps_is_not_replaced_and_its_name_is_only_taken() -> None:
    # The lounge node reaches its own room alone: the kitchen's scene is none of its business.
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "cooking time", key=KITCHEN_NODE_KEY)
        (kitchens,) = cottage.scene_store.scenes

        refused = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "Cooking Time"})

        assert refused.outcome == ("refused", "name_taken")
        assert refused.envelope["say"] == TAKEN, "neither a routine's nor a scene's, by the words"
        assert not questions_to(cottage, "lounge-node"), "nobody was asked"
        assert cottage.scene_store.scenes == (kitchens,)


async def test_a_scene_a_key_may_see_is_replaced_from_another_room_after_the_question() -> None:
    # The kitchen node's witness scope holds the lounge: it may see the lounge's scenes.
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        (lounges,) = cottage.scene_store.scenes

        asked, done = await save(cottage, "date night", key=KITCHEN_NODE_KEY)

        assert asked.envelope["say"] == "Shall I replace date night with the Kitchen as it is now?"
        assert done.detail["replaced"] is True
        (kept,) = cottage.scene_store.scenes
        assert (kept.scene_id, kept.area, kept.saved_by) == (
            lounges.scene_id,
            "kitchen",
            "kitchen-node",
        )


async def test_a_scene_none_of_whose_lights_is_left_may_be_replaced_by_any_key() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "cooking time", key=KITCHEN_NODE_KEY)
        (kitchens,) = cottage.scene_store.scenes
        for light in KITCHEN_LIGHTS:
            cottage.house.remove(light)
        await cottage.clock.advance(1.0)  # the mirror loads the house again

        asked, done = await save(cottage, "cooking time")

        assert asked.envelope["say"] == "Shall I replace cooking time with the Lounge as it is now?"
        assert done.outcome == ("ok", None)
        (kept,) = cottage.scene_store.scenes
        assert (kept.scene_id, kept.area) == (kitchens.scene_id, "lounge")


# ------------------------------------------------------------------------------------------------
# Seeing: every light of it the house still has, or the scene is no name to that key.
# ------------------------------------------------------------------------------------------------


async def test_a_scene_with_a_light_out_of_reach_is_named_only_to_who_may_read_them_all() -> None:
    async with open_cottage(lounge_as_left) as cottage:
        await save(cottage, "date night")
        shelf = next(e for e in cottage.house.registries().entities if e.entity_id == SHELF)
        cottage.house.update_entity(replace(shelf, area_id=AreaId("kitchen")))  # moved, in HA
        await cottage.clock.advance(1.0)

        ran = await cottage.call(
            LOUNGE_NODE_KEY, "run_scene", {"scene": "date night", "idempotency_key": "turn-1"}
        )

        assert "date night" not in await description_of_run_scene(cottage, LOUNGE_NODE_KEY)
        assert "date night" not in await vocabulary_of(cottage, LOUNGE_NODE_KEY)
        assert ran.outcome == ("miss", "no_match")
        assert "date night" in await description_of_run_scene(cottage, KITCHEN_NODE_KEY)
        assert "date night" in await vocabulary_of(cottage, KITCHEN_NODE_KEY)


def kitchen_says_lamp_on(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence("lamp on", heard)


async def test_a_sentence_naming_a_scene_the_speaker_may_not_see_is_home_assistants() -> None:
    # Another room's scene takes no sentence from a node: here one the kitchen cannot read.
    async with open_cottage(kitchen_says_lamp_on) as cottage:
        lamp = SceneLight(entity_ref(cottage, BEDROOM_LAMP), on=True)
        bedrooms = AgentScene(
            SceneId("sc-bedroom"),
            "lamp on",
            AreaId("bedroom"),
            (lamp,),
            ELM_EPOCH,
            ClientId("bedroom-node"),
        )
        cottage.scene_store.edit([bedrooms])
        await cottage.clock.advance(5.0)  # the scenes file is read again

        heard = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("lamp on"))

        assert heard.outcome == ("ok", None)
        assert heard.detail.get("intent") == "HassTurnOn"
        assert "scene" not in heard.detail
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
        assert cottage.state_of(BEDROOM_LAMP) == "off"


# ------------------------------------------------------------------------------------------------
# What a save keeps of a room: its lights, never a group of them; and one room, never a guess.
# ------------------------------------------------------------------------------------------------


def lounge_with_a_group(house: FakeHouse) -> None:
    lounge_as_left(house)
    group = make_entity("light.lounge_all", area="lounge", platform="group")
    house.add_entity(group, "on", entity_id=["light.lounge_lamp", "light.lounge_ceiling"])


async def test_a_group_light_in_the_room_is_not_kept_since_its_members_are() -> None:
    async with open_cottage(lounge_with_a_group) as cottage:
        _, done = await save(cottage, "date night")

        assert done.detail["lights"] == 3
        (kept,) = cottage.scene_store.scenes
        assert {light.light.platform for light in kept.lights} == {"hue"}


def two_rooms_called_living_room(house: FakeHouse) -> None:
    lounge_as_left(house)
    house.add_area(Area(AreaId("hallway"), "Hallway", aliases=("living room",)))


async def test_an_area_name_two_areas_answer_to_names_no_room_to_keep() -> None:
    # The kitchen node may read both the lounge and the hallway: neither is guessed.
    async with open_cottage(two_rooms_called_living_room) as cottage:
        refused = await cottage.call(
            KITCHEN_NODE_KEY, "save_scene", {"name": "evening", "area": "living room"}
        )

        assert refused.outcome == ("miss", "no_match")
        assert not questions_to(cottage, "kitchen-node")
