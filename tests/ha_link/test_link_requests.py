"""`ask`: typed replies, the caller's time limit, errors, drops, and what telemetry says of each."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from haso_house.domain import (
    AuditedTargets,
    CallService,
    CallStatus,
    EntityId,
    FetchHistory,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchSystemLog,
    HaRequestKind,
    HouseService,
    JsonObject,
    LinkDown,
    LinkUp,
    NeverRules,
    RecorderWindow,
    ServiceCall,
)
from haso_house.executor import Executor
from haso_house.ha import VoiceHa
from haso_house.ha.facades import CALL_TIMEOUT_S
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
    LogEvent,
    LogLevel,
    MetricName,
    RequestResult,
    SpanName,
)
from haso_house.testing import (
    Elm,
    InMemoryAuditSink,
    StaticHouseView,
    approval_authority,
    approved_action,
    elm_policy,
    elm_snapshot,
)
from tests.ha_link.harness import Harness, entity_row, extended_entry, state_json

HISTORY = "history/history_during_period"
LAMP = EntityId("light.lounge_lamp")
SECRET_MESSAGE = "Unauthorized: only the owner of Elm Cottage may read this"


def history_request(harness: Harness) -> FetchHistory:
    now = harness.clock.now()
    return FetchHistory(RecorderWindow((LAMP,), now - timedelta(hours=1), now))


async def test_a_request_is_numbered_sent_and_answered_in_the_projects_own_types(
    harness: Harness,
) -> None:
    harness.transport.answer("get_states", [state_json(LAMP, "on", brightness=128)])

    async with harness.running():
        states = await harness.link.ask(FetchStates(), timeout_s=3)
        one = await harness.link.ask(FetchState(LAMP), timeout_s=3)

    assert [state.entity_id for state in states] == [LAMP]
    assert one is not None
    assert one.attributes["brightness"] == 128
    ids: list[Any] = [frame["id"] for frame in harness.transport.sent_of("get_states")]
    assert ids == sorted(ids)
    assert len(set(ids)) == 2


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


async def test_a_service_call_reaches_home_assistant_as_one_explicit_frame(
    harness: Harness,
) -> None:
    harness.transport.answer("call_service", {"context": {"id": "01HZX"}})
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (LAMP,), {"brightness_pct": 40})

    async with harness.running():
        await harness.link.ask(CallService(call), timeout_s=5)

    (frame,) = harness.transport.sent_of("call_service")
    assert frame["target"] == {"entity_id": [LAMP]}
    assert frame["service_data"] == {"brightness_pct": 40}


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


@pytest.mark.parametrize("code", ["unauthorized", "not_found", "home_assistant_error"])
async def test_an_error_frame_becomes_a_failure_that_carries_only_the_short_code(
    harness: Harness, code: str
) -> None:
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


async def test_the_time_limit_is_the_callers_three_seconds_for_one_fifteen_for_another(
    harness: Harness,
) -> None:
    harness.transport.hold(HISTORY)

    async with harness.running():
        request = history_request(harness)
        voice = asyncio.ensure_future(harness.link.ask(request, timeout_s=3))
        operator = asyncio.ensure_future(harness.link.ask(request, timeout_s=15))
        await harness.clock.advance(2.9)
        assert not voice.done()
        await harness.clock.advance(0.2)
        assert voice.done()
        assert not operator.done()
        await harness.clock.advance(11.8)
        assert not operator.done()
        await harness.clock.advance(0.2)
        assert operator.done()

    with pytest.raises(HaRequestTimeoutError):
        voice.result()
    with pytest.raises(HaRequestTimeoutError):
        operator.result()
    timed_out = harness.telemetry.events_named(LogEvent.HA_REQUEST_TIMED_OUT)
    assert [event.fields for event in timed_out] == [
        {"request": HaRequestKind.HISTORY, "timeout_s": 3},
        {"request": HaRequestKind.HISTORY, "timeout_s": 15},
    ]
    assert (
        harness.telemetry.total(
            MetricName.HA_REQUESTS, request=HaRequestKind.HISTORY, result=RequestResult.TIMED_OUT
        )
        == 2
    )
    waited = [
        m.value for m in harness.telemetry.metrics if m.metric is MetricName.HA_REQUEST_DURATION
    ]
    assert waited == [3, 15]  # every wait is a histogram, and this is how long each really was


async def test_a_held_service_call_is_the_links_timeout_under_the_default_executor(
    harness: Harness,
) -> None:
    # The executor bounds every call too. Were its timer due first, the link would see a
    # cancellation, which it reports as nothing, and a wedged Home Assistant would leave no
    # `ha.request.timed_out`. So the DEFAULTS of `VoiceHa` and `Executor` are tested together.
    harness.transport.hold("call_service")
    policy = elm_policy()
    seal, minter = approval_authority()
    call = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))

    async with harness.running():
        connection_id = harness.link.connection_id
        assert connection_id is not None
        voice = VoiceHa(
            harness.link,
            StaticHouseView(replace(elm_snapshot(harness.clock), connection_id=connection_id)),
            NeverRules.with_additions(policy.never),
            AuditedTargets.of(policy),
            harness.telemetry,
            clock=harness.clock,
        )
        executor = Executor(voice, seal, InMemoryAuditSink(), harness.clock, harness.telemetry)
        run = asyncio.ensure_future(executor.execute(approved_action(minter, (call,))))
        await harness.clock.advance(CALL_TIMEOUT_S)  # the facade's bound, not the executor's
        assert run.done(), "whichever timer it was, the call is over; nothing may hang here"
        report = await run

    assert [outcome.status for outcome in report.outcomes] == [CallStatus.TIMED_OUT]
    told = [event.event for event in harness.telemetry.events]
    # The order an operator reads: the link names the dead call, THEN the executor gives up.
    assert told.index(LogEvent.HA_REQUEST_TIMED_OUT) < told.index(LogEvent.EXECUTOR_CALL_FAILED)
    assert len(harness.telemetry.events_named(LogEvent.HA_REQUEST_TIMED_OUT)) == 1
    assert (
        harness.telemetry.total(
            MetricName.HA_REQUESTS, request=HaRequestKind.ACTUATE, result=RequestResult.TIMED_OUT
        )
        == 1
    )


async def test_a_reply_that_comes_after_its_asker_gave_up_disturbs_nobody(
    harness: Harness,
) -> None:
    harness.transport.hold(HISTORY)
    harness.transport.answer("get_states", [])

    async with harness.running():
        slow = asyncio.ensure_future(harness.link.ask(history_request(harness), timeout_s=3))
        await harness.clock.advance(3)
        assert slow.done()
        assert isinstance(slow.exception(), HaRequestTimeoutError)
        late_id = harness.transport.sent_of(HISTORY)[0]["id"]
        harness.transport.push_frame(
            {"id": late_id, "type": "result", "success": True, "result": {}}
        )
        harness.transport.push_frame({"id": 9999, "type": "result", "success": True, "result": {}})

        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()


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


async def test_a_drop_fails_every_request_in_flight_as_unavailable(harness: Harness) -> None:
    harness.transport.hold(HISTORY)
    harness.transport.hold("get_states")

    async with harness.running():
        asks = [
            asyncio.ensure_future(harness.link.ask(history_request(harness), timeout_s=15)),
            asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=15)),
            asyncio.ensure_future(harness.link.ask(FetchState(LAMP), timeout_s=15)),
        ]
        await harness.clock.settle()
        harness.transport.drop()
        await harness.until(lambda: all(ask.done() for ask in asks))

    for ask in asks:
        assert isinstance(ask.exception(), HouseUnavailableError)
    assert harness.clock.monotonic() == 0  # at once, not when their time ran out
    assert harness.telemetry.total(MetricName.HA_REQUESTS, result=RequestResult.UNAVAILABLE) == 3


async def test_asking_while_disconnected_fails_at_once_and_sends_nothing(harness: Harness) -> None:
    with pytest.raises(HouseUnavailableError):
        await harness.link.ask(FetchStates(), timeout_s=15)

    assert harness.transport.sent == []
    assert harness.clock.sleepers == 0
    (span,) = harness.telemetry.spans_named(SpanName.HA_REQUEST)
    assert span.attributes == {"request": HaRequestKind.STATES, "result": RequestResult.UNAVAILABLE}
    assert "ha_connection_id" not in span.context


async def test_asking_between_a_drop_and_the_reconnect_fails_at_once(harness: Harness) -> None:
    async with harness.running():
        harness.transport.drop()
        await harness.until(lambda: harness.link.connection_id is None)

        with pytest.raises(HouseUnavailableError):
            await harness.link.ask(FetchStates(), timeout_s=15)


async def test_concurrent_askers_never_send_a_number_out_of_order(harness: Harness) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        replies = await asyncio.gather(
            *(harness.link.ask(FetchStates(), timeout_s=3) for _ in range(20))
        )

    assert replies == [()] * 20
    ids: list[Any] = [frame["id"] for frame in harness.transport.sent if "id" in frame]
    assert ids == sorted(set(ids))  # the scripted Home Assistant would have answered id_reuse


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
