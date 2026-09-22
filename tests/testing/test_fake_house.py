from __future__ import annotations

from datetime import timedelta

import pytest

from haso_house.domain import (
    AreaId,
    EntityId,
    EntityRef,
    EventOrigin,
    HouseService,
    NeverRules,
    Recognition,
    RecognitionSource,
    RecorderWindow,
    RegistryChanged,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogLevel,
)
from haso_house.testing import (
    KITCHEN_BUTTON,
    KITCHEN_SPEAKER_DEVICE,
    Elm,
    FakeClock,
    FakeHouse,
    elm_cottage,
    elm_policy,
    make_entity,
    make_state,
)


def _house() -> tuple[FakeHouse, FakeClock, list[StateChanged | RegistryChanged]]:
    clock = FakeClock()
    house = elm_cottage(clock)
    events: list[StateChanged | RegistryChanged] = []
    house.subscribe(events.append)
    return house, clock, events


def test_elm_cottage_has_five_rooms_and_enough_lights_to_cross_both_limits() -> None:
    house, _, _ = _house()
    registries = house.registries()

    lights = [entity for entity in registries.entities if entity.domain == "light"]
    assert {area.area_id for area in registries.areas} == {
        "hallway", "kitchen", "lounge", "study", "bedroom",
    }  # fmt: skip
    assert len(lights) == 14, "thirteen ordinary lights, and the door release that poses as one"
    assert len([light for light in lights if light.ref.platform == "hue"]) == 13
    assert len({entity.ref for entity in registries.entities}) == len(registries.entities)


def test_elm_cottage_has_something_for_every_never_rule_and_a_pinned_witness() -> None:
    house, _, _ = _house()
    rules = NeverRules.with_additions(elm_policy().never)
    by_id = {entity.entity_id: entity for entity in house.registries().entities}

    for entity_id in (Elm.front_door, Elm.garage_door, Elm.server_rack, Elm.door_release):
        assert rules.match(by_id[entity_id]) is not None, entity_id
    assert by_id[Elm.door_release].domain == "light", "an ACTUATABLE domain, on purpose"
    assert by_id[Elm.door_release].area_id == "hallway", "inside the kitchen node's witness scope"
    assert by_id[EntityId("cover.study_hatch")].device_class is None
    assert rules.match(by_id[EntityId("cover.study_hatch")]) is not None
    for entity_id in (Elm.kitchen_ceiling, Elm.lounge_blind, Elm.kitchen_button):
        assert rules.match(by_id[entity_id]) is None, entity_id
    assert by_id[Elm.kitchen_button].ref == KITCHEN_BUTTON
    assert by_id[Elm.garage_door].area_id is None


async def test_setting_a_state_fires_an_event_with_old_and_new() -> None:
    house, clock, events = _house()
    await clock.advance(60)

    house.set_state(Elm.kitchen_ceiling, "on", brightness=128)

    (event,) = events
    assert isinstance(event, StateChanged)
    assert event.old_state is not None
    assert event.new_state is not None
    assert (event.old_state.state, event.new_state.state) == ("off", "on")
    assert event.origin is EventOrigin.LOCAL
    assert event.new_state.last_changed == clock.now()
    assert event.new_state.attributes["brightness"] == 128


async def test_an_attribute_only_update_keeps_last_changed_and_what_it_was_not_given() -> None:
    house, clock, _ = _house()
    house.set_state(Elm.kitchen_ceiling, "on", brightness=128, color_temp_kelvin=2700)
    turned_on = clock.now()
    await clock.advance(30)

    house.set_state(Elm.kitchen_ceiling, "on", brightness=64)

    state = house.state_of(Elm.kitchen_ceiling)
    assert state is not None
    assert state.last_changed == turned_on
    assert state.last_updated == clock.now()
    assert state.attributes == {"brightness": 64, "color_temp_kelvin": 2700}


def test_a_button_press_is_an_off_to_on_edge_and_can_be_forged_as_remote() -> None:
    house, _, events = _house()

    house.press(Elm.kitchen_button)
    house.release(Elm.kitchen_button)
    forged = house.press(Elm.kitchen_button, origin=EventOrigin.REMOTE)

    assert [type(event) for event in events] == [StateChanged] * 3
    assert forged.origin is EventOrigin.REMOTE
    assert forged.old_state is not None
    assert forged.old_state.state == "off"


def test_a_rename_keeps_platform_and_unique_id_and_fires_a_registry_event() -> None:
    house, _, events = _house()

    house.rename(Elm.kitchen_ceiling, EntityId("light.kitchen_main"))

    by_id = {entity.entity_id: entity for entity in house.registries().entities}
    assert Elm.kitchen_ceiling not in by_id
    assert by_id[EntityId("light.kitchen_main")].ref == EntityRef(
        "light", "hue", "elm-kitchen-ceiling"
    )
    assert house.state_of(EntityId("light.kitchen_main")) is not None
    assert isinstance(events[-1], RegistryChanged)


def test_moving_an_entity_to_another_room_fires_a_registry_event() -> None:
    house, _, events = _house()

    house.update_entity(make_entity("light.kitchen_table", area="lounge", platform="hue"))

    moved = next(e for e in house.registries().entities if e.entity_id == "light.kitchen_table")
    assert moved.area_id == AreaId("lounge")
    assert isinstance(events[-1], RegistryChanged)


def test_the_recogniser_knows_only_what_it_was_taught_and_an_area_only_through_a_device() -> None:
    house, _, _ = _house()
    taught = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence("Turn on the kitchen  lights", taught)
    house.script_sentence("Turn on the lights", taught, needs_area_context=True)

    assert house.recognise("  turn on the KITCHEN lights ") is taught
    assert house.recognise("open the pod bay doors").source is RecognitionSource.NONE
    assert house.recognise("turn on the lights").source is RecognitionSource.NONE, "which room?"
    assert house.recognise("turn on the lights", KITCHEN_SPEAKER_DEVICE) is taught


_S = HouseService
_SPEAKER, _HEATING, _BLIND = Elm.kitchen_speaker, Elm.lounge_thermostat, Elm.lounge_blind


@pytest.mark.parametrize(
    ("service", "entity_id", "data", "state", "attribute"),
    [
        (_S.LIGHT_TURN_ON, Elm.kitchen_ceiling, {"brightness_pct": 40}, "on", ("brightness", 102)),
        (_S.MEDIA_PLAY, _SPEAKER, {}, "playing", None),
        (_S.MEDIA_VOLUME_SET, _SPEAKER, {"volume_level": 0.2}, "idle", ("volume_level", 0.2)),
        (_S.MEDIA_NEXT, _SPEAKER, {}, "idle", None),
        (_S.CLIMATE_SET_TEMPERATURE, _HEATING, {"temperature": 21}, "heat", ("temperature", 21)),
        (_S.CLIMATE_SET_HVAC_MODE, _HEATING, {"hvac_mode": "off"}, "off", None),
        (_S.COVER_OPEN, _BLIND, {}, "open", None),
        (_S.COVER_SET_POSITION, _BLIND, {"position": 30}, "open", ("current_position", 30)),
        (_S.COVER_SET_POSITION, _BLIND, {"position": 0}, "closed", ("current_position", 0)),
        (_S.COVER_STOP, _BLIND, {}, "closed", None),
    ],
)
def test_a_service_call_changes_the_house_the_way_home_assistant_would(
    service: HouseService,
    entity_id: EntityId,
    data: dict[str, float | str],
    state: str,
    attribute: tuple[str, float] | None,
) -> None:
    house, _, _ = _house()
    call = ServiceCall(service, (entity_id,), data)

    house.carry_out(call)

    after = house.state_of(entity_id)
    assert after is not None
    assert after.state == state
    if attribute is not None:
        assert after.attributes[attribute[0]] == attribute[1]
    assert house.service_calls == [call]


def test_activating_a_scene_stamps_the_time_and_running_a_script_changes_nothing() -> None:
    house, clock, _ = _house()

    house.carry_out(ServiceCall(HouseService.SCENE_TURN_ON, (EntityId("scene.kitchen_cooking"),)))
    house.carry_out(ServiceCall(HouseService.SCRIPT_TURN_ON, (Elm.goodnight,)))

    scene = house.state_of(EntityId("scene.kitchen_cooking"))
    script = house.state_of(Elm.goodnight)
    assert scene is not None
    assert script is not None
    assert scene.state == clock.now().isoformat()
    assert script.state == "off"


def test_a_device_that_is_unavailable_never_obeys_and_the_call_still_succeeds() -> None:
    # Home Assistant accepts the call, quietly skips the dead target, and answers success.
    house, _, events = _house()
    table = EntityId("light.kitchen_table")
    house.set_state(table, "unavailable")
    events.clear()
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling, table))

    house.carry_out(call)

    changed = [event.entity_id for event in events if isinstance(event, StateChanged)]
    assert changed == [Elm.kitchen_ceiling]
    assert _state(house, table) == "unavailable"
    assert _state(house, Elm.kitchen_ceiling) == "on"
    assert house.service_calls == [call], "the call was accepted, as it is by the real thing"


def _state(house: FakeHouse, entity_id: EntityId) -> str:
    state = house.state_of(entity_id)
    assert state is not None
    return state.state


def test_a_call_on_an_unknown_entity_changes_nothing_at_all() -> None:
    house, _, events = _house()
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling, EntityId("light.attic")))

    with pytest.raises(KeyError):
        house.carry_out(call)

    assert events == []
    assert house.service_calls == []


async def test_the_recorder_answers_history_statistics_and_logbook_from_what_happened() -> None:
    house, clock, _ = _house()
    start = clock.now()
    for reading in ("21.0", "19.5", "unavailable", "22.5"):
        await clock.advance(600)
        house.set_state(Elm.kitchen_temperature, reading)
    window = RecorderWindow((Elm.kitchen_temperature,), start, clock.now())

    history = house.recorder.history(window)
    (summary,) = house.recorder.statistics(window)
    logbook = house.recorder.logbook(window)

    assert [sample.state for sample in history] == ["20.5", "21.0", "19.5", "unavailable", "22.5"]
    assert (summary.minimum, summary.maximum) == (19.5, 22.5)
    assert summary.mean == pytest.approx(20.875)  # pyright: ignore[reportUnknownMemberType]  # approx is untyped
    assert logbook[-1].message == "changed to 22.5"
    assert logbook[-1].name == "Kitchen Temperature"


async def test_entities_without_numbers_have_no_statistics_and_windows_are_respected() -> None:
    house, clock, _ = _house()
    await clock.advance(3600)
    late = RecorderWindow((Elm.kitchen_ceiling,), clock.now(), clock.now() + timedelta(hours=1))

    assert house.recorder.statistics(late) == ()
    assert house.recorder.logbook(late) == ()
    # As the real recorder does, history opens with the state the window BEGAN in.
    assert house.recorder.history(late) == (StateSample(Elm.kitchen_ceiling, "off", late.start),)


def test_the_system_log_is_newest_first() -> None:
    house, clock, _ = _house()
    house.recorder.log_problem(clock.now(), "components.demo", "first")
    house.recorder.log_problem(
        clock.now() + timedelta(seconds=5), "components.demo", "second", SystemLogLevel.WARNING
    )

    assert [entry.message for entry in house.recorder.system_log()] == ["second", "first"]


def test_the_past_can_be_back_filled_without_living_through_it() -> None:
    house, clock, _ = _house()
    yesterday = clock.now() - timedelta(days=1)
    house.recorder.remember(make_state("light.hallway_porch", "on", yesterday))
    window = RecorderWindow((EntityId("light.hallway_porch"),), yesterday, clock.now())

    assert [sample.state for sample in house.recorder.history(window)] == ["on", "off"]
    assert house.recorder.logbook(window)[0].name == "Hallway Porch"
