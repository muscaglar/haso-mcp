"""The roles: what each offers, what a link failure looks like, who can act."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, get_origin, get_type_hints

import pytest

from haso_house.domain import (
    AgendaWindow,
    CallService,
    EntityId,
    FetchLocation,
    FetchNotifyActions,
    FetchState,
    FetchSystemLog,
    HaRequest,
    HouseService,
    RecorderWindow,
    ServiceCall,
    StateChanged,
)
from haso_house.ha import (
    HouseholdHa,
    LocationHa,
    NotifyActionsHa,
    OperatorHa,
    VoiceHa,
    WeatherHa,
    WitnessHa,
)
from haso_house.ports import (
    HaRequestFailedError,
    HouseError,
    HouseUnavailableError,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, elm_cottage
from tests.ha_facades.voice_rig import VoiceRig, last_hour, voice_rig

KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))


def _public_members(facade: type[object]) -> set[str]:
    return {name for name, _ in inspect.getmembers(facade) if not name.startswith("_")}


def _today(clock: FakeClock) -> AgendaWindow:
    return AgendaWindow(clock.now(), clock.now() + timedelta(days=1))


def test_each_facade_offers_its_role_and_not_one_method_more() -> None:
    assert _public_members(VoiceHa) == {"call_service", "recognise", "history", "statistics"}
    assert _public_members(OperatorHa) == {"history", "logbook", "system_log"}
    assert _public_members(WitnessHa) == {"watch", "current_state"}
    assert _public_members(HouseholdHa) == {"calendar_events"}
    assert _public_members(WeatherHa) == {"forecast"}  # tests/ha_facades/test_weather_facade.py
    assert _public_members(LocationHa) == {"location"}
    assert list(inspect.signature(LocationHa.location).parameters) == ["self"], "nothing to aim"
    assert _public_members(NotifyActionsHa) == {"names"}  # `lint` reads them; PhoneHa sends
    assert list(inspect.signature(NotifyActionsHa.names).parameters) == ["self"]


def _deaf_listener(event: StateChanged) -> None:
    del event


def _example_of(annotation: object, clock: FakeClock) -> object:
    """An argument of the annotated type, pointed at the front door lock where one can be."""
    if annotation is RecorderWindow:
        return last_hour(clock, Elm.front_door)
    if annotation is AgendaWindow:
        return _today(clock)
    if annotation is EntityId:
        return Elm.front_door
    if get_origin(annotation) is Callable:
        return _deaf_listener
    raise AssertionError(f"give this test an example of {annotation!r}, then read what it proves")


@pytest.mark.parametrize(
    "facade", [OperatorHa, WitnessHa, HouseholdHa, LocationHa, NotifyActionsHa]
)
async def test_whatever_a_read_only_facade_is_asked_nothing_actuates_and_the_house_is_unchanged(
    facade: Callable[[FakeHaLink], object],
) -> None:
    # EVERY public method, found by looking: one added tomorrow is exercised without being listed.
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    before = link.house.states()
    reader = facade(link)
    reads = 0

    for name in sorted(_public_members(type(reader))):
        method = getattr(reader, name)
        hints = get_type_hints(method)
        parameters = inspect.signature(method).parameters
        result = method(**{each: _example_of(hints[each], clock) for each in parameters})
        if inspect.isawaitable(result):
            reads += 1
            await result
        elif callable(result):  # `watch` hands back how to stop watching
            result()

    assert reads and len(link.asked) == reads, "every read did reach the link"
    assert not [request for request in link.asked if isinstance(request, CallService)]
    assert link.service_calls == ()
    assert link.house.states() == before


type _Ask = Callable[[VoiceRig], Awaitable[object]]

_ASKS: dict[type[HaRequest[Any]], _Ask] = {
    CallService: lambda rig: rig.voice.call_service(KITCHEN_ON),
    FetchSystemLog: lambda rig: OperatorHa(rig.link).system_log(),
    FetchState: lambda rig: WitnessHa(rig.link).current_state(Elm.kitchen_button),
    FetchLocation: lambda rig: LocationHa(rig.link).location(),
    FetchNotifyActions: lambda rig: NotifyActionsHa(rig.link).names(),
}


# The one facade with checks and telemetry of its own meets every failure. A read-only facade
# hands its request to the link and nothing more: one failure each, for the operator's reads and
# for the witness's (whose "no state" must never be what a lost connection looks like).
@pytest.mark.parametrize(
    ("request_type", "failure"),
    [
        (CallService, "refused"),
        (CallService, "down"),
        (CallService, "dropped"),
        (FetchSystemLog, "refused"),
        (FetchState, "down"),
        (FetchLocation, "refused"),
        (FetchNotifyActions, "refused"),
    ],
)
async def test_a_link_failure_reaches_the_caller_unchanged_and_is_nobodys_alert(
    request_type: type[HaRequest[Any]], failure: str
) -> None:
    rig = voice_rig()
    before = rig.house.states()
    refusal = HaRequestFailedError("unauthorized")
    if failure == "refused":
        rig.link.fail_next(request_type, refusal)
    elif failure == "down":
        rig.link.disconnect()
    else:
        rig.link.hold(request_type)
    asked = asyncio.ensure_future(_ASKS[request_type](rig))
    await rig.clock.settle()
    if failure == "dropped":  # in the middle of the call: whether it was carried out is unknown
        rig.link.disconnect()

    with pytest.raises(HouseError) as raised:
        await asked

    assert raised.value is refusal or type(raised.value) is HouseUnavailableError
    assert (raised.value is refusal) == (failure == "refused")
    assert len(rig.link.asked) == 1, "the facade had no objection, and it never retries"
    assert rig.link.service_calls == ()
    assert rig.house.states() == before
    assert rig.telemetry.events == [], "the two layers agreed, so this is no facade block"
    assert rig.telemetry.metrics == []
