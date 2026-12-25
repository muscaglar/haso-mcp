"""Agent scenes as values: what one holds, how it is written down, what a light is kept as."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from haso_house.domain import (
    ActionKind,
    AgentScene,
    AreaId,
    ClampKind,
    ClientId,
    EntityAction,
    EntityId,
    EntityRef,
    IdempotencyKey,
    InvalidValueError,
    JsonValue,
    LightLook,
    NumericClamp,
    RunSceneRequest,
    SaveSceneRequest,
    SceneId,
    SceneLight,
    SceneLimitError,
    SceneRun,
    is_scene_name,
    save_question,
    saved_beside,
    say_lights_gone,
    say_too_many_lights,
    scene_named,
    scenes_from_wire,
    scenes_to_wire,
    seen_light,
    without,
)
from haso_house.testing import ELM_EPOCH, make_entity, make_state

LAMP = make_entity("light.lounge_lamp", area="lounge", platform="hue")
CEILING = make_entity("light.lounge_ceiling", area="lounge", platform="hue")
WHITE = NumericClamp("elm.white", ClampKind.SET_COLOR_TEMP, 2200.0, 6500.0)
DIM = NumericClamp("elm.dim", ClampKind.SET_BRIGHTNESS, 10.0, 80.0)
LAMP_ONLY = NumericClamp("elm.lamp", ClampKind.SET_BRIGHTNESS, 0.0, 20.0, entity=LAMP.ref)


def scene(name: str = "date night", scene_id: str = "sc-1", *lights: SceneLight) -> AgentScene:
    held = lights or (
        SceneLight(LAMP.ref, on=True, look=LightLook(30.0, color=(255, 140, 0))),
        SceneLight(CEILING.ref, on=False),
    )
    return AgentScene(
        SceneId(scene_id), name, AreaId("lounge"), held, ELM_EPOCH, ClientId("lounge-node")
    )


# ---------------------------------------------------------------- what a scene holds


def test_a_light_is_brought_back_by_the_action_its_state_asks_for() -> None:
    assert SceneLight(LAMP.ref, on=False).kind is ActionKind.TURN_OFF
    assert SceneLight(LAMP.ref, on=True).kind is ActionKind.TURN_ON
    assert SceneLight(LAMP.ref, True, LightLook(40.0)).kind is ActionKind.SET_LIGHT


@pytest.mark.parametrize(
    ("ref", "on", "look"),
    [
        (EntityRef("switch", "hue", "elm-plug"), True, None),
        (LAMP.ref, False, LightLook(40.0)),
    ],
    ids=["not a light", "off with a look"],
)
def test_a_scene_holds_lights_and_an_off_light_has_no_look(
    ref: EntityRef, on: bool, look: LightLook | None
) -> None:
    with pytest.raises(InvalidValueError):
        SceneLight(ref, on, look)


@pytest.mark.parametrize(
    "change",
    [
        {"scene_id": SceneId("-leading-dash")},
        {"scene_id": SceneId("has space")},
        {"scene_id": SceneId("x" * 65)},
        {"name": "two\nlines"},
        {"name": " padded"},
        {"name": "1234"},
        {"name": "x" * 41},
        {"area": AreaId("")},
        {"saved_by": ClientId("")},
        {"lights": ()},
        {"lights": tuple(SceneLight(LAMP.ref, on=False) for _ in range(2))},
        {"saved_at": datetime(2026, 3, 2, 8, 0)},  # noqa: DTZ001  a time with no zone, on purpose
    ],
    ids=str,
)
def test_a_scene_refuses_what_no_scenes_file_may_hold(change: dict[str, Any]) -> None:
    with pytest.raises(InvalidValueError):
        replace(scene(), **change)


def test_a_scene_holds_at_most_what_a_key_moves_alone() -> None:
    lights = tuple(SceneLight(EntityRef("light", "hue", f"elm-{n}"), on=False) for n in range(33))

    with pytest.raises(InvalidValueError):
        scene("many", "sc-2", *lights)
    assert len(scene("many", "sc-2", *lights[:32]).lights) == 32


@pytest.mark.parametrize(
    ("text", "ok"),
    [("date night", True), ("Rosé & Wine", True), ("", False), ("42", False), (" x", False)],
)
def test_a_name_is_one_line_with_a_letter(text: str, ok: bool) -> None:
    assert is_scene_name(text) is ok


# ---------------------------------------------------------------- the scenes file, written down


def test_a_scene_is_written_and_read_back_whole() -> None:
    kept = (scene(), scene("reading", "sc-2", SceneLight(LAMP.ref, True, LightLook(70.0, 2700.0))))

    wire = scenes_to_wire(kept)

    assert wire["format"] == 1
    assert scenes_from_wire(wire) == kept
    lamp = wire["scenes"][0]["lights"][0]  # type: ignore[index]  # a JSON object, shaped above
    assert lamp == {
        "entity": {"domain": "light", "platform": "hue", "unique_id": "elm-lounge-lamp"},
        "on": True,
        "brightness": 30.0,
        "color": "#ff8c00",
    }


def _scene_wire(**change: JsonValue) -> dict[str, JsonValue]:
    return {**scene().to_wire(), **change}


def _light_wire(**change: JsonValue) -> dict[str, JsonValue]:
    light = {"entity": {"domain": "light", "platform": "hue", "unique_id": "elm-x"}, "on": True}
    return {**light, **change}


@pytest.mark.parametrize(
    "wire",
    [
        [],
        {"format": 2, "scenes": []},
        {"format": True, "scenes": []},
        {"format": 1, "scenes": {}},
        {"format": 1, "scenes": [], "extra": 1},
        {"format": 1, "scenes": [7]},
        {"format": 1, "scenes": [_scene_wire(stranger=1)]},
        {"format": 1, "scenes": [_scene_wire(lights={})]},
        {"format": 1, "scenes": [_scene_wire(saved_at="yesterday")]},
        {"format": 1, "scenes": [_scene_wire(name=7)]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(on="yes")])]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(color="sunset")])]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(brightness=True)])]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(color_temp=float("inf"))])]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(entity="light.x")])]},
        {"format": 1, "scenes": [_scene_wire(lights=[_light_wire(on=False, brightness=3)])]},
        {"format": 1, "scenes": [_scene_wire(), _scene_wire(name="other")]},
        {"format": 1, "scenes": [_scene_wire(), _scene_wire(id="sc-2", name="Date Night!")]},
    ],
    ids=str,
)
def test_a_file_is_read_whole_or_not_at_all(wire: JsonValue) -> None:
    # A scene skipped here would be written out of the file at the next save.
    with pytest.raises(InvalidValueError):
        scenes_from_wire(wire)


def test_a_night_light_kept_as_zero_by_an_early_version_is_read_as_lit() -> None:
    lights: list[JsonValue] = [_light_wire(brightness=0.0, color_temp=2700.0)]

    (kept,) = scenes_from_wire({"format": 1, "scenes": [_scene_wire(lights=lights)]})

    (light,) = kept.lights
    assert (light.on, light.look) == (True, LightLook(1.0, color_temp=2700.0)), "0 % is off"


# ---------------------------------------------------------------- names, saving beside, deleting


def test_a_sentence_names_a_scene_as_it_would_name_a_routine() -> None:
    kept = (scene(), scene("reading", "sc-2"))

    assert scene_named(kept, "Date-Night!") is kept[0]
    assert scene_named(kept, "datenight") is kept[0]
    assert scene_named(kept, "date night please") is None
    assert scene_named(kept, "!!!") is None


def test_a_new_scene_is_added_and_one_of_a_name_in_use_replaced_where_it_stands() -> None:
    first, second = scene(), scene("reading", "sc-2")
    again = scene("Date Night", "sc-9", SceneLight(LAMP.ref, on=False))

    added, none = saved_beside((first,), second, most=2)
    replaced, earlier = saved_beside(added, again, most=2)

    assert (added, none) == ((first, second), None)
    assert earlier is first
    assert replaced == (replace(again, scene_id=SceneId("sc-1")), second), "its id is kept"


def test_no_new_scene_is_kept_beyond_the_most_policy_allows() -> None:
    with pytest.raises(SceneLimitError):
        saved_beside((scene(),), scene("reading", "sc-2"), most=1)


def test_a_scene_is_deleted_by_its_id_and_an_unknown_id_deletes_nothing() -> None:
    first, second = scene(), scene("reading", "sc-2")

    assert without((first, second), SceneId("sc-1")) == ((second,), first)
    assert without((first, second), SceneId("sc-7")) == ((first, second), None)


# ---------------------------------------------------------------- what a light is kept as


@pytest.mark.parametrize("state", [None, "unavailable", "unknown", "flickering"])
def test_a_light_whose_state_does_not_say_is_not_kept(state: str | None) -> None:
    told = None if state is None else make_state("light.lounge_lamp", state)

    assert seen_light(LAMP, told, ()) is None


def test_off_is_off_and_a_lit_light_that_says_no_more_is_on() -> None:
    off = seen_light(LAMP, make_state("light.lounge_lamp", "off", brightness=100), ())
    on = seen_light(LAMP, make_state("light.lounge_lamp", "on", color_mode="onoff"), ())

    assert off == SceneLight(LAMP.ref, on=False)
    assert on == SceneLight(LAMP.ref, on=True)


def test_a_lit_light_keeps_its_brightness_and_the_colour_or_white_of_its_mode() -> None:
    colour = make_state(
        "light.lounge_lamp", "on", brightness=77, color_mode="xy", rgb_color=[255, 140, 0]
    )
    white = make_state(
        "light.lounge_lamp",
        "on",
        color_mode="color_temp",
        color_temp_kelvin=2700,
        rgb_color=[1, 2, 3],
    )

    assert seen_light(LAMP, colour, ()) == SceneLight(
        LAMP.ref, True, LightLook(30.0, color=(255, 140, 0))
    )
    assert seen_light(LAMP, white, ()) == SceneLight(LAMP.ref, True, LightLook(color_temp=2700.0))


@pytest.mark.parametrize(
    ("level", "percent"), [(1, 1.0), (2, 1.0), (3, 1.0), (4, 2.0), (255, 100.0)]
)
def test_a_lit_light_is_never_kept_as_dark(level: int, percent: float) -> None:
    dim = make_state("light.lounge_lamp", "on", brightness=level, color_mode="brightness")

    assert seen_light(LAMP, dim, ()) == SceneLight(LAMP.ref, True, LightLook(percent))


def test_a_colour_that_is_no_colour_is_not_kept() -> None:
    black = make_state(
        "light.lounge_lamp", "on", brightness=255, color_mode="hs", rgb_color=[0, 0, 0]
    )

    assert seen_light(LAMP, black, ()) == SceneLight(LAMP.ref, True, LightLook(100.0))


def test_every_number_is_kept_inside_its_clamp_and_a_pinned_clamp_wins() -> None:
    bright = make_state(
        "light.lounge_lamp", "on", brightness=255, color_mode="color_temp", color_temp_kelvin=9000
    )
    ceiling = make_state("light.lounge_ceiling", "on", brightness=255, color_mode="brightness")

    lamp = seen_light(LAMP, bright, (WHITE, DIM, LAMP_ONLY))
    top = seen_light(CEILING, ceiling, (WHITE, DIM, LAMP_ONLY))

    assert lamp == SceneLight(LAMP.ref, True, LightLook(20.0, 6500.0))
    assert top == SceneLight(CEILING.ref, True, LightLook(80.0))


def test_with_no_clamp_a_number_is_still_kept_inside_what_a_light_is_ever_sent() -> None:
    odd = make_state(
        "light.lounge_lamp", "on", brightness=300, color_mode="color_temp", color_temp_kelvin=500
    )

    assert seen_light(LAMP, odd, ()) == SceneLight(LAMP.ref, True, LightLook(100.0, 1000.0))


# ---------------------------------------------------------------- requests and the run


def test_the_two_requests_bound_their_names_and_digest_what_is_asked() -> None:
    with pytest.raises(InvalidValueError):
        SaveSceneRequest("")
    with pytest.raises(InvalidValueError):
        RunSceneRequest("x" * 41, IdempotencyKey("turn-1"))
    with pytest.raises(InvalidValueError):
        RunSceneRequest("date night", IdempotencyKey(""))
    run = RunSceneRequest("date night", IdempotencyKey("turn-1"))

    assert run.digest == replace(run, idempotency_key=IdempotencyKey("turn-2"), dry_run=True).digest
    assert SaveSceneRequest("date night").digest != SaveSceneRequest("date night", "lounge").digest


def test_a_run_is_one_action_per_light_and_names_no_light_back() -> None:
    lamp, ceiling = (
        EntityAction(ActionKind.SET_LIGHT, (LAMP,), look=LightLook(30.0)),
        EntityAction(ActionKind.TURN_OFF, (CEILING,)),
    )
    run = SceneRun(SceneId("sc-1"), (lamp, ceiling))

    assert run.entities == (LAMP, CEILING)
    assert run.named_ids == frozenset()
    assert run.part_for(CEILING.entity_id) is ceiling
    assert run.part_for(EntityId("light.lounge_shelf")) is None
    assert lamp.part_for(EntityId("light.anything")) is lamp
    for parts in ((), (lamp, lamp), (EntityAction(ActionKind.TURN_OFF, (LAMP, CEILING)),)):
        with pytest.raises(InvalidValueError):
            SceneRun(SceneId("sc-1"), parts)


def test_what_is_said_counts_and_names_only_what_the_person_must_hear() -> None:
    assert save_question("Lounge", "date night", replacing=False) == (
        "Shall I save the Lounge as date night?"
    )
    assert save_question("Lounge", "date night", replacing=True) == (
        "Shall I replace date night with the Lounge as it is now?"
    )
    assert say_too_many_lights(6) == "That's more lights than one scene may keep, which is 6."
    assert say_lights_gone(1) == "Done, but 1 of those lights isn't there any more."
    assert say_lights_gone(2) == "Done, but 2 of those lights aren't there any more."
