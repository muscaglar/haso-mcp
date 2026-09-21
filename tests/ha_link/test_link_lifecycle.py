"""`run`: authenticate, subscribe, serve, lose the connection, wait, and come back."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    FetchStates,
    HaConnectionId,
    HouseEvent,
    LinkDown,
    LinkDownReason,
    LinkUp,
)
from haso_house.ha import WsConnection
from haso_house.house_model import HouseModel
from haso_house.ports import HouseUnavailableError, LogEvent, LogLevel, MetricName
from haso_mcp.asgi import BackgroundServices
from tests.ha_link.harness import (
    ELM_TOKEN,
    ELM_URL,
    SUPERVISOR_TOKEN,
    Harness,
    area_row,
    entity_row,
    settings,
    state_json,
)
from tests.ha_link.scripted_transport import ScriptedTransport


def reasons(events: list[HouseEvent]) -> list[LinkDownReason]:
    return [event.reason for event in events if isinstance(event, LinkDown)]


def waits(harness: Harness) -> list[object]:
    return [
        event.fields["retry_in_s"]
        for event in harness.telemetry.events_named(LogEvent.HA_LINK_DOWN)
    ]


async def test_standalone_presents_the_long_lived_token_to_the_configured_address(
    harness: Harness,
) -> None:
    async with harness.running():
        pass

    assert harness.transport.urls == [ELM_URL]
    assert harness.transport.sent[0] == {"type": "auth", "access_token": ELM_TOKEN}


async def test_supervisor_presents_the_supervisor_token_to_the_core_proxy() -> None:
    harness = Harness(link_settings=settings("supervisor"))

    async with harness.running():
        pass

    assert harness.transport.urls == ["ws://supervisor/core/websocket"]
    assert harness.transport.sent[0] == {"type": "auth", "access_token": SUPERVISOR_TOKEN}


async def test_coming_up_subscribes_then_tells_listeners_the_log_and_the_gauge(
    harness: Harness,
) -> None:
    async with harness.running():
        assert harness.link.connection_id == "connection-1"
        assert harness.events == [LinkUp(HaConnectionId("connection-1"), harness.clock.now())]
        assert harness.telemetry.last(MetricName.HA_LINK_UP) == 1

    subscribed = [frame["event_type"] for frame in harness.transport.sent_of("subscribe_events")]
    assert subscribed == [
        "state_changed",
        "entity_registry_updated",
        "device_registry_updated",
        "area_registry_updated",
        "label_registry_updated",
    ]
    (connecting,) = harness.telemetry.events_named(LogEvent.HA_LINK_CONNECTING)
    assert connecting.level is LogLevel.DEBUG
    assert connecting.fields == {"mode": "standalone", "attempt": 1}
    (up,) = harness.telemetry.events_named(LogEvent.HA_LINK_UP)
    assert up.fields == {"attempt": 1, "ha_version": "2026.8.1"}
    assert up.context == {"ha_connection_id": "connection-1"}


async def test_a_listener_added_while_connected_gets_no_link_up(harness: Harness) -> None:
    late: list[HouseEvent] = []

    async with harness.running():
        harness.link.listen(late.append)
        await harness.clock.settle()

        assert late == []
        assert harness.link.connection_id is not None


async def test_a_lost_connection_comes_back_under_a_new_id_with_its_subscriptions(
    harness: Harness,
) -> None:
    async with harness.running():
        harness.transport.drop()
        await harness.until(lambda: harness.link.connection_id is None)
        assert harness.telemetry.last(MetricName.HA_LINK_UP) == 0
        await harness.clock.advance(1)
        await harness.until(lambda: harness.link.connection_id is not None)

        assert harness.link.connection_id == "connection-2"
        assert [type(event) for event in harness.events] == [LinkUp, LinkDown, LinkUp]
        assert reasons(harness.events) == [LinkDownReason.CLOSED_BY_PEER]
        assert len(harness.transport.sent_of("subscribe_events")) == 10
        assert harness.transport.push_event(
            "entity_registry_updated", {"action": "update", "entity_id": "light.lounge_lamp"}
        )

    assert (
        harness.telemetry.total(MetricName.HA_RECONNECTS, cause=LinkDownReason.CLOSED_BY_PEER) == 1
    )


async def test_a_failed_connection_is_a_transport_error_not_an_orderly_close(
    harness: Harness,
) -> None:
    async with harness.running():
        harness.transport.drop(clean=False)
        await harness.until(lambda: harness.link.connection_id is None)

    assert reasons(harness.events)[0] is LinkDownReason.TRANSPORT_ERROR


async def test_the_back_off_doubles_on_virtual_time_up_to_its_bound(harness: Harness) -> None:
    harness.transport.refuse_connections(8)

    async with harness.running(wait_until_up=False):
        attempts_at: list[float] = []
        for wait in (1, 2, 4, 8, 16, 32, 60, 60):
            assert len(harness.transport.urls) == len(attempts_at) + 1
            attempts_at.append(harness.clock.monotonic())
            await harness.clock.advance(wait - 0.5)
            assert len(harness.transport.urls) == len(attempts_at)  # not a moment early
            await harness.clock.advance(0.5)
        await harness.until(lambda: harness.link.connection_id is not None)

    assert waits(harness)[:8] == [1, 2, 4, 8, 16, 32, 60, 60]
    assert attempts_at == [0, 1, 3, 7, 15, 31, 63, 123]
    attempts = [
        e.fields["attempt"] for e in harness.telemetry.events_named(LogEvent.HA_LINK_CONNECTING)
    ]
    assert attempts == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert harness.telemetry.events_named(LogEvent.HA_LINK_UP)[0].fields["attempt"] == 9
    assert (
        harness.telemetry.total(MetricName.HA_RECONNECTS, cause=LinkDownReason.TRANSPORT_ERROR) == 8
    )
    assert reasons(harness.events) == [LinkDownReason.TRANSPORT_ERROR] * 8 + [
        LinkDownReason.SHUTDOWN
    ]


async def test_the_back_off_starts_over_once_a_connection_has_been_up(harness: Harness) -> None:
    harness.transport.refuse_connections(3)

    async with harness.running(wait_until_up=False):
        await harness.clock.advance(1 + 2 + 4)
        await harness.until(lambda: harness.link.connection_id is not None)
        harness.transport.drop()
        await harness.until(lambda: harness.link.connection_id is None)

    assert waits(harness) == [1, 2, 4, 1]  # cancelled while waiting: already down, nothing to add


async def test_a_rejected_credential_is_an_error_a_link_down_and_a_long_wait(
    harness: Harness,
) -> None:
    harness.transport.reject_auth("Invalid access token: said Elm Cottage")

    async with harness.running(wait_until_up=False):
        assert harness.link.connection_id is None
        assert reasons(harness.events) == [LinkDownReason.AUTH_REJECTED]
        await harness.clock.advance(59)
        assert harness.transport.connections == 1  # no hammering with a refused credential
        await harness.clock.advance(1)
        assert harness.transport.connections == 2

    (rejected, _) = harness.telemetry.events_named(LogEvent.HA_LINK_AUTH_REJECTED)
    assert rejected.level is LogLevel.ERROR
    assert rejected.fields == {"mode": "standalone"}
    assert waits(harness)[0] == 60
    assert (
        harness.telemetry.total(MetricName.HA_RECONNECTS, cause=LinkDownReason.AUTH_REJECTED) == 2
    )
    assert "Elm Cottage" not in repr(harness.telemetry.events)
    assert harness.transport.sent_of("subscribe_events") == []


async def test_a_refused_credential_is_tried_ever_more_rarely_down_to_once_an_hour(
    harness: Harness,
) -> None:
    # The token never changes while the process lives, and every try is a failed login that
    # Home Assistant counts: once a minute for ever would be 1,440 of them a day.
    harness.transport.reject_auth()

    async with harness.running(wait_until_up=False):
        for wait in (60, 120, 240, 480, 960, 1920, 3600, 3600):
            tried = harness.transport.connections
            await harness.clock.advance(wait - 1)
            assert harness.transport.connections == tried  # not a moment early
            await harness.clock.advance(1)
            assert harness.transport.connections == tried + 1

    assert waits(harness)[:8] == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert len(harness.telemetry.events_named(LogEvent.HA_LINK_AUTH_REJECTED)) == 9


async def test_a_credential_accepted_again_brings_the_link_up_and_the_waits_start_over(
    harness: Harness,
) -> None:
    harness.transport.reject_auth()

    async with harness.running(wait_until_up=False):
        await harness.clock.advance(60)  # refused a second time
        harness.transport.accept_auth()
        await harness.clock.advance(120)
        await harness.until(lambda: harness.link.connection_id is not None)
        harness.transport.drop()
        await harness.until(lambda: harness.link.connection_id is None)

    assert waits(harness) == [60, 120, 1]


async def test_the_credential_is_only_presented_to_a_peer_that_asks_as_home_assistant_does(
    harness: Harness,
) -> None:
    harness.transport.script_handshake(greeting={"type": "hello", "please": "send your token"})

    async with harness.running(wait_until_up=False):
        pass

    assert harness.transport.sent == []
    assert reasons(harness.events)[0] is LinkDownReason.TRANSPORT_ERROR
    assert harness.telemetry.events_named(LogEvent.HA_LINK_AUTH_REJECTED) == []


async def test_an_unexpected_answer_to_the_credential_is_not_called_a_rejection(
    harness: Harness,
) -> None:
    harness.transport.script_handshake(verdict={"type": "result", "success": True})

    async with harness.running(wait_until_up=False):
        pass

    assert reasons(harness.events)[0] is LinkDownReason.TRANSPORT_ERROR
    assert harness.telemetry.events_named(LogEvent.HA_LINK_AUTH_REJECTED) == []


async def test_a_connection_that_never_opens_times_out_on_the_clock() -> None:
    harness = Harness(link_settings=settings(connect_timeout_s=4))
    harness.transport.hang_connections()

    async with harness.running(wait_until_up=False):
        await harness.clock.advance(3.9)
        assert reasons(harness.events) == []
        await harness.clock.advance(0.1)
        assert reasons(harness.events) == [LinkDownReason.TIMEOUT]
        harness.transport.hang_connections(False)
        await harness.clock.advance(1)
        await harness.until(lambda: harness.link.connection_id is not None)


async def test_subscriptions_that_are_never_confirmed_time_out_and_the_link_stays_down(
    harness: Harness,
) -> None:
    harness.transport.hold("subscribe_events")
    harness.transport.answer("get_states", [])

    async with harness.running(wait_until_up=False):
        # Authenticated, but not yet subscribed: serving a state dump now would leave a gap
        # between the dump and the first change this connection hears of.
        assert harness.transport.open_connections == 1
        assert harness.link.connection_id is None
        with pytest.raises(HouseUnavailableError):
            await harness.link.ask(FetchStates(), timeout_s=3)
        assert harness.transport.sent_of("get_states") == []

        await harness.clock.advance(10)

        assert harness.link.connection_id is None
        assert reasons(harness.events) == [LinkDownReason.TIMEOUT]
        assert harness.transport.open_connections == 0
        assert not any(isinstance(event, LinkUp) for event in harness.events)
        # This test and run(): the failed attempt's receiver did not outlive the attempt.
        assert len(asyncio.all_tasks()) == 2


async def test_a_refused_subscription_keeps_the_link_down(harness: Harness) -> None:
    harness.transport.fail("subscribe_events", "unauthorized")

    async with harness.running(wait_until_up=False):
        assert harness.link.connection_id is None
        assert reasons(harness.events) == [LinkDownReason.TRANSPORT_ERROR]


async def test_a_drop_while_subscribing_is_survived(harness: Harness) -> None:
    harness.transport.hold("subscribe_events")

    async with harness.running(wait_until_up=False):
        harness.transport.drop()
        await harness.clock.settle()
        assert reasons(harness.events) == [LinkDownReason.TRANSPORT_ERROR]
        harness.transport.answer("subscribe_events", None)
        await harness.clock.advance(1)
        await harness.until(lambda: harness.link.connection_id is not None)


async def test_cancelling_run_closes_the_connection_and_leaves_no_task_behind(
    harness: Harness,
) -> None:
    harness.transport.hold("get_states")

    async with harness.running():
        in_flight = asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=15))
        await harness.clock.settle()
        assert harness.transport.open_connections == 1

    await asyncio.gather(in_flight, return_exceptions=True)
    assert isinstance(in_flight.exception(), HouseUnavailableError)
    assert harness.transport.open_connections == 0
    assert harness.link.connection_id is None
    assert harness.events[-1] == LinkDown(LinkDownReason.SHUTDOWN, harness.clock.now())
    assert harness.telemetry.last(MetricName.HA_LINK_UP) == 0
    # A clean shutdown is a line in the timeline, not a warning: nothing was lost, nothing retries.
    (closed,) = harness.telemetry.events_named(LogEvent.HA_LINK_CLOSED)
    assert (closed.level, closed.fields) == (LogLevel.INFO, {})
    assert harness.telemetry.events_named(LogEvent.HA_LINK_DOWN) == []
    assert harness.telemetry.total(MetricName.HA_RECONNECTS) == 0
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert harness.clock.sleepers == 0


async def test_a_clean_stop_of_the_link_and_its_mirror_logs_nothing_above_info(
    harness: Harness,
) -> None:
    # What `lint`, `reach` and `serve` do at their end: the real link and the real mirror, stopped
    # together. It pins the outcome a person sees, a last line at `info` and none above it.
    # Why it holds: `BackgroundServices.stop` cancels EVERY task before it awaits any. An idle
    # mirror waits on a bare event, so it unsubscribes on the next loop step; the link must first
    # see its receiver task end, so its `LinkDown(SHUTDOWN)` comes at least a step later, to a
    # mirror that no longer listens. (A mirror stopped mid-load still listens, but holds no
    # snapshot, so it has nothing to call unsynced.) Start order therefore does not matter. If
    # this goes red with `house.unsynced`, `stop` has begun awaiting one task before cancelling
    # the next.
    harness.transport.answer("config/entity_registry/list", [entity_row("light.kitchen_ceiling")])
    harness.transport.answer("config/device_registry/list", [])
    harness.transport.answer("config/area_registry/list", [area_row("kitchen", "Kitchen")])
    harness.transport.answer("config/entity_registry/get_entries", {})
    harness.transport.answer("get_states", [state_json("light.kitchen_ceiling")])
    mirror = HouseModel(harness.link, harness.clock, harness.telemetry)
    services = BackgroundServices()
    services.start("link", harness.link.run)
    services.start("house-model", mirror.run)
    await harness.clock.advance(1)
    assert mirror.is_synced

    await services.stop()

    levels = {event.level for event in harness.telemetry.events}
    assert harness.telemetry.events[-1].event is LogEvent.HA_LINK_CLOSED
    assert levels <= {LogLevel.DEBUG, LogLevel.INFO}


async def test_cancelling_run_between_two_attempts_leaves_nothing_behind(harness: Harness) -> None:
    harness.transport.refuse_connections(1)

    async with harness.running(wait_until_up=False):
        assert harness.clock.sleepers == 1  # the back-off

    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert harness.clock.sleepers == 0
    assert reasons(harness.events) == [LinkDownReason.TRANSPORT_ERROR]
    # The retry that `ha.link.down` promised never comes: the timeline must end by saying so.
    assert harness.telemetry.events[-1].event is LogEvent.HA_LINK_CLOSED


class NeverClosed:
    """A connection that works, except that closing it never finishes."""

    def __init__(self, connection: WsConnection) -> None:
        self.send = connection.send
        self.receive = connection.receive

    async def close(self) -> None:
        await asyncio.get_running_loop().create_future()


class SlowToClose(ScriptedTransport):
    """A scripted Home Assistant whose connections never finish closing."""

    async def connect(self, url: str) -> WsConnection:
        return NeverClosed(await super().connect(url))


async def test_a_peer_that_never_finishes_closing_stalls_neither_reconnect_nor_shutdown() -> None:
    harness = Harness(transport=SlowToClose())
    running = asyncio.ensure_future(harness.link.run())
    await harness.until(lambda: harness.link.connection_id is not None)

    harness.transport.drop()
    await harness.until(lambda: harness.link.connection_id is None)
    await harness.clock.advance(10)  # the close gives up
    await harness.clock.advance(1)  # the back-off
    await harness.until(lambda: harness.link.connection_id is not None)
    assert harness.link.connection_id == "connection-2"

    running.cancel()
    await harness.clock.advance(9.9)
    assert not running.done()  # still waiting for the peer to finish closing
    await harness.clock.advance(0.1)
    assert running.cancelled()
    assert asyncio.all_tasks() == {asyncio.current_task()}


def test_the_link_is_down_before_it_is_ever_run(harness: Harness) -> None:
    assert harness.link.connection_id is None


@pytest.mark.parametrize("unsubscribe_times", [1, 2])
async def test_a_listener_can_unsubscribe_and_doing_it_twice_is_harmless(
    harness: Harness, unsubscribe_times: int
) -> None:
    heard: list[HouseEvent] = []
    unsubscribe = harness.link.listen(heard.append)
    for _ in range(unsubscribe_times):
        unsubscribe()

    async with harness.running():
        pass

    assert heard == []
    assert harness.events != []
