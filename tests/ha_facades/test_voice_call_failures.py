"""When the call itself fails, VoiceHa says so. It never turns a failure into a success.

The executor records a call as executed when `call_service` returns. So every way Home Assistant
or the link can let a call down has to come out of it as the error the port documents.
"""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.ha_requests import CallService
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
)
from haso_house.testing.elm_cottage import Elm
from tests.ha_facades.voice_rig import voice_rig

KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))


async def test_a_lost_connection_is_reported_as_such_and_nothing_is_carried_out() -> None:
    rig = voice_rig()
    rig.link.disconnect()

    with pytest.raises(HouseUnavailableError):
        await rig.voice.call_service(KITCHEN_ON)

    assert rig.link.service_calls == ()


async def test_a_call_home_assistant_refuses_is_an_error_and_not_a_facade_block() -> None:
    rig = voice_rig()
    rig.link.fail_next(CallService, HaRequestFailedError("not_found"))

    with pytest.raises(HaRequestFailedError) as failed:
        await rig.voice.call_service(KITCHEN_ON)

    assert failed.value.code == "not_found"
    assert rig.sent == [KITCHEN_ON], "the facade had no objection: the frame did leave"
    assert rig.state(Elm.kitchen_ceiling) == "off"
    assert rig.telemetry.events == [], "the two layers agreed, so this is nobody's alert"
    assert rig.telemetry.metrics == []


async def test_a_held_call_runs_out_of_time_after_five_virtual_seconds() -> None:
    rig = voice_rig()
    rig.link.hold(CallService)
    call = asyncio.ensure_future(rig.voice.call_service(KITCHEN_ON))

    await rig.clock.advance(4.9)
    assert not call.done()
    await rig.clock.advance(0.1)

    assert call.done(), "five virtual seconds are the whole call budget"
    with pytest.raises(HaRequestTimeoutError):
        await call
    assert rig.state(Elm.kitchen_ceiling) == "off"
    assert rig.telemetry.events == []


async def test_a_connection_that_drops_mid_call_leaves_the_outcome_unknown() -> None:
    rig = voice_rig()
    rig.link.hold(CallService)
    call = asyncio.ensure_future(rig.voice.call_service(KITCHEN_ON))
    await rig.clock.settle()

    rig.link.disconnect()

    with pytest.raises(HouseUnavailableError):
        await call
    assert rig.telemetry.events == []


async def test_the_call_after_a_failed_one_is_made_afresh() -> None:
    rig = voice_rig()
    rig.link.fail_next(CallService, HaRequestFailedError("unknown_error"))

    with pytest.raises(HaRequestFailedError):
        await rig.voice.call_service(KITCHEN_ON)
    await rig.voice.call_service(KITCHEN_ON)

    assert rig.sent == [KITCHEN_ON, KITCHEN_ON], "the facade itself never retries"
    assert rig.link.service_calls == (KITCHEN_ON,)
    assert rig.state(Elm.kitchen_ceiling) == "on"
