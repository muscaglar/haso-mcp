"""From a kept scene to a run on today's house: by reference, failing closed, one part per light.

A reference two entities carry is no light of the scene's (the house cannot tell which), a light
the house lost is counted as gone, and a sentence names a scene only when the house is synced.
"""

from __future__ import annotations

from haso_house.domain import (
    ActionKind,
    AgentScene,
    AreaId,
    ClientId,
    EntityId,
    HaConnectionId,
    HouseSnapshot,
    LightLook,
    SceneId,
    SceneLight,
)
from haso_house.testing import (
    ELM_EPOCH,
    FakeClock,
    InMemorySceneStore,
    RecordingOutboxCue,
    elm_snapshot,
    lounge_node,
    make_entity,
)
from haso_house.usecases import AgentScenes
from haso_house.usecases.agent_scenes import SceneRuns, refs_of, scene_run
from tests.usecases_actuation.rig import Rig

LAMP = make_entity("light.lounge_lamp", area="lounge", platform="hue")
SHELF = make_entity("light.lounge_shelf", area="lounge", platform="hue")


def date_night() -> AgentScene:
    lights = (
        SceneLight(LAMP.ref, True, LightLook(30.0, color=(255, 140, 0))),
        SceneLight(SHELF.ref, on=False),
    )
    return AgentScene(
        SceneId("sc-1"), "date night", AreaId("lounge"), lights, ELM_EPOCH, ClientId("lounge-node")
    )


def with_a_twin_of_the_lamp(snapshot: HouseSnapshot) -> HouseSnapshot:
    """The house after an integration was set up twice: two entities carry the lamp's reference."""
    twin = make_entity(
        "light.lounge_lamp_2", area="lounge", platform="hue", unique_id="elm-lounge-lamp"
    )
    return HouseSnapshot.build(
        entities=[*snapshot.entities.values(), twin],
        areas=snapshot.areas.values(),
        states=snapshot.states.values(),
        synced_at=snapshot.synced_at,
        connection_id=HaConnectionId("fake-connection-2"),
    )


def test_each_light_the_house_has_is_one_part_of_the_run() -> None:
    run, gone = scene_run(date_night(), elm_snapshot(FakeClock()))

    assert run is not None
    assert gone == 0
    assert [(part.kind, part.entities[0].entity_id) for part in run.parts] == [
        (ActionKind.SET_LIGHT, EntityId("light.lounge_lamp")),
        (ActionKind.TURN_OFF, EntityId("light.lounge_shelf")),
    ]


def test_a_reference_two_entities_carry_is_no_light_of_the_scene() -> None:
    twins = with_a_twin_of_the_lamp(elm_snapshot(FakeClock()))

    run, gone = scene_run(date_night(), twins)

    assert LAMP.ref not in refs_of(twins)
    assert gone == 1
    assert run is not None
    assert [part.entities[0].entity_id for part in run.parts] == [EntityId("light.lounge_shelf")]


def test_only_lights_are_indexed() -> None:
    index = refs_of(elm_snapshot(FakeClock()))

    assert index
    assert {ref.domain for ref in index} == {"light"}


async def test_a_sentence_names_no_scene_while_the_house_is_not_synced() -> None:
    rig = Rig()
    store = InMemorySceneStore([date_night()])
    book = AgentScenes(store, rig.policy, RecordingOutboxCue(), rig.clock, rig.telemetry, most=5)
    await book.reload()
    runs = SceneRuns(rig.deps, book)

    seen = runs.spoken("date night", lounge_node())
    rig.house.replace(None)

    assert seen == date_night()
    assert runs.spoken("date night", lounge_node()) is None
    assert runs.spoken("something else", lounge_node()) is None
    assert runs.names_for(lounge_node()) == ()
