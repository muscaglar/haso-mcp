"""Where the in-memory house must do what Home Assistant does, or a test on it lies.

What a service call leaves behind, what a dead or an unknown target costs, which times an
update moves, where a recorder window opens; and that Elm Cottage holds something for every
NEVER rule to bite on. That the house records, renames and tells its subscribers is seen by the
tests that use it.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from haso_house.domain import (
    EntityId,
    HouseService,
    NeverRules,
    RecorderWindow,
    RegistryChanged,
    ServiceCall,
    StateChanged,
    StateSample,
)
from haso_house.testing import KITCHEN_BUTTON, Elm, FakeClock, FakeHouse, elm_cottage, elm_policy


def _house() -> tuple[FakeHouse, FakeClock, list[StateChanged | RegistryChanged]]:
    clock = FakeClock()
    house = elm_cottage(clock)
    events: list[StateChanged | RegistryChanged] = []
    house.subscribe(events.append)
    return house, clock, events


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


_S = HouseService
_SPEAKER, _HEATING, _BLIND = Elm.kitchen_speaker, Elm.lounge_thermostat, Elm.lounge_blind


@pytest.mark.parametrize(
    ("service", "entity_id", "data", "state", "attribute"),
    [
        # a state of the service's own, and a percentage turned into Home Assistant's 0 to 255
        (_S.LIGHT_TURN_ON, Elm.kitchen_ceiling, {"brightness_pct": 40}, "on", ("brightness", 102)),
        # an attribute only: the state stays
        (_S.MEDIA_VOLUME_SET, _SPEAKER, {"volume_level": 0.2}, "idle", ("volume_level", 0.2)),
        # the state is what the service data says
        (_S.CLIMATE_SET_HVAC_MODE, _HEATING, {"hvac_mode": "off"}, "off", None),
        (_S.COVER_SET_POSITION, _BLIND, {"position": 30}, "open", ("current_position", 30)),
        (_S.COVER_SET_POSITION, _BLIND, {"position": 0}, "closed", ("current_position", 0)),
        # a service that leaves no trace in the state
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


async def test_entities_without_numbers_have_no_statistics_and_windows_are_respected() -> None:
    house, clock, _ = _house()
    await clock.advance(3600)
    late = RecorderWindow((Elm.kitchen_ceiling,), clock.now(), clock.now() + timedelta(hours=1))

    assert house.recorder.statistics(late) == ()
    assert house.recorder.logbook(late) == ()
    # As the real recorder does, history opens with the state the window BEGAN in.
    assert house.recorder.history(late) == (StateSample(Elm.kitchen_ceiling, "off", late.start),)
