"""`ask`: typed replies, errors, a reply that crosses a drop or a cancellation, and telemetry."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest

from haso_house.domain import (
    CallService,
    EntityId,
    FetchHistory,
    FetchRegistries,
    FetchStates,
    FetchSystemLog,
    HaRequestKind,
    HouseService,
    JsonObject,
    LinkDown,
    LinkUp,
    RecorderWindow,
    ServiceCall,
)
from haso_house.ports import (
    HaRequestFailedError,
    LogEvent,
    LogLevel,
    MetricName,
    RequestResult,
    SpanName,
)
from tests.ha_link.harness import Harness, entity_row, extended_entry

HISTORY = "history/history_during_period"
LAMP = EntityId("light.lounge_lamp")
SECRET_MESSAGE = "Unauthorized: only the owner of Elm Cottage may read this"


def history_request(harness: Harness) -> FetchHistory:
    now = harness.clock.now()
    return FetchHistory(RecorderWindow((LAMP,), now - timedelta(hours=1), now))


async def test_the_registries_take_a_second_round_for_the_extended_entries(
    harness: Harness,
) -> None:
    def entries(frame: JsonObject) -> dict[str, Any]:
        ids: Any = frame["entity_ids"]
        return {entity_id: extended_entry(entity_id, aliases=["big blind"]) for entity_id in ids}

    harness.transport.answer("config/entity_registry/list", [entity_row("cover.lounge_blind")])
    harness.transport.answer("config/device_registry/list", [])
    harness.transport.answer("config/area_registry/list", [])
    harness.transport.answer("get_states", [])
    harness.transport.answer("config/entity_registry/get_entries", entries)

    async with harness.running():
        registries = await harness.link.ask(FetchRegistries(), timeout_s=10)

    assert registries.entities[0].aliases == ("big blind",)
    (asked,) = harness.transport.sent_of("config/entity_registry/get_entries")
    assert asked["entity_ids"] == ["cover.lounge_blind"]


async def test_a_call_confirmed_just_before_the_connection_closes_is_a_success(
    harness: Harness,
) -> None:
    # A restart answers what it still can and hangs up. The light did turn on: saying "outcome
    # unknown" would have the person told that something failed.
    harness.transport.answer("call_service", {"context": {"id": "01HZX"}})
    harness.transport.close_after("call_service")
    call = CallService(ServiceCall(HouseService.LIGHT_TURN_ON, (LAMP,)))

    async with harness.running():
        assert await harness.link.ask(call, timeout_s=5) is None
        await harness.until(lambda: harness.link.connection_id is None)

    requests = HaRequestKind.ACTUATE
    assert harness.telemetry.total(MetricName.HA_REQUESTS, request=requests) == 1
    assert (
        harness.telemetry.total(MetricName.HA_REQUESTS, request=requests, result=RequestResult.OK)
        == 1
    )


async def test_an_error_frame_becomes_a_failure_that_carries_only_the_short_code(
    harness: Harness,
) -> None:
    code = "unauthorized"
    harness.transport.fail("system_log/list", code, SECRET_MESSAGE)

    async with harness.running():
        with pytest.raises(HaRequestFailedError) as failure:
            await harness.link.ask(FetchSystemLog(), timeout_s=15)

    assert failure.value.code == code
    assert "Elm Cottage" not in str(failure.value)
    assert "Elm Cottage" not in repr(failure.value.__dict__)
    (logged,) = harness.telemetry.events_named(LogEvent.HA_REQUEST_FAILED)
    assert logged.level is LogLevel.WARNING
    assert logged.fields == {"request": HaRequestKind.SYSTEM_LOG, "error_code": code}
    assert "Elm Cottage" not in repr(harness.telemetry.events)
    assert "Elm Cottage" not in repr(harness.telemetry.spans)


async def test_a_reply_that_crosses_its_callers_cancellation_leaves_the_link_up(
    harness: Harness,
) -> None:
    # Home Assistant is slow and its reply arrives as the caller gives up: a voice budget that
    # ran out, a client that went away. The reply finds its request abandoned a moment ago; if
    # that ended the receive loop, `run` would end with it and the house would stay unreachable
    # until somebody restarted the server.
    harness.transport.hold(HISTORY)
    harness.transport.answer("get_states", [])

    async with harness.running() as running:
        slow = asyncio.ensure_future(harness.link.ask(history_request(harness), timeout_s=3))
        await harness.clock.settle()
        late_id = harness.transport.sent_of(HISTORY)[0]["id"]

        slow.cancel()
        harness.transport.push_frame(
            {"id": late_id, "type": "result", "success": True, "result": {}}
        )
        await harness.clock.settle()

        assert slow.cancelled()
        assert not running.done()
        assert harness.link.connection_id == "connection-1"
        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()
    assert [type(event) for event in harness.events] == [LinkUp, LinkDown]  # up until shutdown


async def test_a_call_the_codec_refuses_is_reported_as_failed_and_never_sent(
    harness: Harness,
) -> None:
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (LAMP,))
    object.__setattr__(call, "data", {"area_id": "lounge"})

    async with harness.running():
        with pytest.raises(HaRequestFailedError) as failure:
            await harness.link.ask(CallService(call), timeout_s=5)

    assert failure.value.code == "codec_refused_request"
    assert harness.transport.sent_of("call_service") == []
    (logged,) = harness.telemetry.events_named(LogEvent.HA_REQUEST_FAILED)
    assert logged.fields == {
        "request": HaRequestKind.ACTUATE,
        "error_code": "codec_refused_request",
    }


async def test_a_reply_the_codec_cannot_read_is_reported_as_failed(harness: Harness) -> None:
    harness.transport.answer("get_states", {"this is": "not a list of states"})

    async with harness.running():
        with pytest.raises(HaRequestFailedError) as failure:
            await harness.link.ask(FetchStates(), timeout_s=3)

    assert failure.value.code == "undecodable_reply"


async def test_every_request_is_a_span_a_counter_and_a_duration_under_the_connection_id(
    harness: Harness,
) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        await harness.link.ask(FetchStates(), timeout_s=3)

    (span,) = harness.telemetry.spans_named(SpanName.HA_REQUEST)
    assert span.attributes == {"request": HaRequestKind.STATES, "result": RequestResult.OK}
    assert span.context == {"ha_connection_id": "connection-1"}
    assert span.finished
    assert (
        harness.telemetry.total(
            MetricName.HA_REQUESTS, request=HaRequestKind.STATES, result=RequestResult.OK
        )
        == 1
    )
    assert harness.telemetry.last(MetricName.HA_REQUEST_DURATION, request=HaRequestKind.STATES) == 0


async def test_a_cancelled_request_cleans_up_and_is_not_counted_as_any_result(
    harness: Harness,
) -> None:
    harness.transport.hold("get_states")

    async with harness.running():
        abandoned = asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=15))
        await harness.clock.settle()
        abandoned.cancel()
        await asyncio.gather(abandoned, return_exceptions=True)

        assert abandoned.cancelled()
        assert harness.clock.sleepers == 0
        assert harness.telemetry.total(MetricName.HA_REQUESTS) == 0
