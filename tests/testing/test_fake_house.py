"""Where the in-memory house must do what Home Assistant does, or a test on it lies.

What a dead target costs. That the house carries calls out, records, renames and tells its
subscribers is seen by the tests that use it.
"""

from __future__ import annotations

from haso_house.domain import EntityId, HouseService, RegistryChanged, ServiceCall, StateChanged
from haso_house.testing import Elm, FakeClock, FakeHouse, elm_cottage


def _house() -> tuple[FakeHouse, FakeClock, list[StateChanged | RegistryChanged]]:
    clock = FakeClock()
    house = elm_cottage(clock)
    events: list[StateChanged | RegistryChanged] = []
    house.subscribe(events.append)
    return house, clock, events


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
