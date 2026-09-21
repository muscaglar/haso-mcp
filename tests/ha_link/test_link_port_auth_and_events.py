"""The link fits its port, keeps its credential to itself, and fans house events out."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from haso_house.domain import (
    EventOrigin,
    FetchStates,
    FetchSystemLog,
    HouseEvent,
    InvalidValueError,
    JsonObject,
    RegistryChanged,
    RegistryKind,
    StateChanged,
)
from haso_house.ha import LinkSettings, WebsocketsTransport, WsHaLink, WsTransport
from haso_house.ha import link as link_module
from haso_house.ports import HaLink, LogEvent, LogLevel
from tests.ha_link.harness import (
    ELM_TOKEN,
    ELM_URL,
    SUPERVISOR_TOKEN,
    Harness,
    settings,
    state_changed_data,
)
from tests.ha_link.scripted_transport import ScriptedTransport


def test_the_websocket_link_is_a_ha_link(harness: Harness) -> None:
    link: HaLink = harness.link

    assert isinstance(link, WsHaLink)
    assert link.connection_id is None


def test_both_transports_are_transports() -> None:
    transports: list[WsTransport] = [ScriptedTransport(), WebsocketsTransport()]

    assert len(transports) == 2


def everything_recorded(harness: Harness) -> str:
    telemetry = harness.telemetry
    return repr((telemetry.events, telemetry.spans, telemetry.metrics, harness.events))


def test_the_token_is_not_in_the_repr_of_the_settings() -> None:
    for link_settings, token in (
        (settings(), ELM_TOKEN),
        (settings("supervisor"), SUPERVISOR_TOKEN),
    ):
        assert token not in repr(link_settings)
        assert token not in str(link_settings)
        assert link_settings.token == token


async def test_the_token_goes_into_exactly_one_frame_per_connection(harness: Harness) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        await harness.link.ask(FetchStates(), timeout_s=3)
        harness.transport.drop()
        await harness.clock.advance(1)
        await harness.until(lambda: harness.link.connection_id is not None)

    carrying = [frame for frame in harness.transport.sent if ELM_TOKEN in repr(frame)]
    assert [frame["type"] for frame in carrying] == ["auth", "auth"]


async def test_the_token_is_in_no_log_field_span_metric_or_exception_whatever_happens(
    harness: Harness,
) -> None:
    raised: list[Any] = []
    harness.transport.fail("system_log/list", "unauthorized", f"bad token {ELM_TOKEN}")
    harness.transport.hold("get_states")

    async with harness.running():
        asks: list[asyncio.Future[Any]] = [
            asyncio.ensure_future(harness.link.ask(FetchSystemLog(), timeout_s=3)),
            asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=3)),
            asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=30)),
        ]
        await harness.clock.advance(3)
        harness.transport.reject_auth(f"Invalid access token {ELM_TOKEN}")
        harness.transport.drop(clean=False)
        await harness.clock.advance(1)
        await harness.clock.advance(60)
        raised.extend(await asyncio.gather(*asks, return_exceptions=True))

    assert len(raised) == 3
    for error in raised:
        chain: BaseException | None = error
        while chain is not None:
            assert ELM_TOKEN not in str(chain)
            assert ELM_TOKEN not in repr(chain)
            chain = chain.__cause__ or chain.__context__
    assert ELM_TOKEN not in everything_recorded(harness)


@pytest.mark.parametrize(
    ("fields", "complaint"),
    [
        ({"token": ""}, "credential"),
        ({"url": ""}, "address"),
        ({"connect_timeout_s": 0}, "timeouts"),
        ({"backoff_min_s": 0}, "timeouts"),
        ({"backoff_min_s": 61}, "timeouts"),
    ],
)
def test_unusable_settings_are_refused_without_repeating_the_token(
    fields: dict[str, Any], complaint: str
) -> None:
    arguments: dict[str, Any] = {"mode": "standalone", "url": ELM_URL, "token": ELM_TOKEN}

    with pytest.raises(InvalidValueError, match=complaint) as refusal:
        LinkSettings(**{**arguments, **fields})

    assert ELM_TOKEN not in str(refusal.value)


def test_supervisor_mode_needs_no_address_and_ignores_one() -> None:
    assert settings("supervisor").endpoint == "ws://supervisor/core/websocket"
    ignored = LinkSettings("supervisor", ELM_URL, SUPERVISOR_TOKEN)
    assert ignored.endpoint == "ws://supervisor/core/websocket"
    assert settings().endpoint == ELM_URL


BUTTON = "binary_sensor.kitchen_confirm_button"


def state_changes(events: list[HouseEvent]) -> list[StateChanged]:
    return [event for event in events if isinstance(event, StateChanged)]


@pytest.mark.parametrize(
    ("reported", "origin"), [("LOCAL", EventOrigin.LOCAL), ("REMOTE", EventOrigin.REMOTE)]
)
async def test_a_state_change_reaches_listeners_with_the_origin_exactly_as_reported(
    harness: Harness, reported: str, origin: EventOrigin
) -> None:
    async with harness.running():
        harness.transport.push_event(
            "state_changed", state_changed_data(BUTTON, "off", "on"), origin=reported
        )
        await harness.until(lambda: len(harness.events) > 1)

    (change,) = state_changes(harness.events)
    assert change.entity_id == BUTTON
    assert change.origin is origin


async def test_registry_updates_reach_listeners_in_the_order_home_assistant_sent_them(
    harness: Harness,
) -> None:
    async with harness.running():
        harness.transport.push_event("area_registry_updated", {"action": "create"})
        harness.transport.push_event("label_registry_updated", {"action": "update"})
        await harness.until(lambda: len(harness.events) > 2)

    changed = [event.registry for event in harness.events if isinstance(event, RegistryChanged)]
    assert changed == [RegistryKind.AREA, RegistryKind.LABEL]


async def test_an_undecodable_event_is_dropped_and_said_so_and_the_loop_lives_on(
    harness: Harness,
) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        harness.transport.push_event(
            "state_changed", state_changed_data(BUTTON, "off", "on"), origin=None
        )
        harness.transport.push_event("state_changed", {"entity_id": "Button.Odd-One"})
        harness.transport.push_frame(
            {"id": 1, "type": "event", "event": {"event_type": "a_stranger"}}
        )
        harness.transport.push_frame({"type": "pong", "id": 77})
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "on", "off"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()

    dropped = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert [event.fields for event in dropped] == [{"error_type": "HaDecodeError"}] * 2
    assert dropped[0].level is LogLevel.WARNING
    assert dropped[0].context == {"ha_connection_id": "connection-1"}
    assert BUTTON not in repr(harness.telemetry.events)


async def test_even_a_bug_in_the_codec_cannot_end_the_receive_loop(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Events are third-party data. Whatever one manages to break, the house stays reachable.
    real = link_module.decode_event

    def buggy(frame: JsonObject) -> StateChanged | RegistryChanged | None:
        if "poison" in repr(frame):
            raise RecursionError("a bug nobody has found yet")
        return real(frame)

    monkeypatch.setattr(link_module, "decode_event", buggy)

    async with harness.running():
        harness.transport.push_event("state_changed", {"poison": True})
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

    (dropped,) = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert dropped.fields == {"error_type": "RecursionError"}


async def test_a_listener_that_raises_breaks_neither_the_others_nor_the_connection(
    harness: Harness,
) -> None:
    def faulty(event: HouseEvent) -> None:
        raise LookupError("a bug in a listener")

    after: list[HouseEvent] = []
    harness.link.listen(faulty)
    harness.link.listen(after.append)
    harness.transport.answer("get_states", [])

    async with harness.running():
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "on", "off"))
        await harness.until(lambda: len(state_changes(after)) == 2)

        assert harness.link.connection_id == "connection-1"
        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()

    assert len(state_changes(harness.events)) == 2
    failures = harness.telemetry.events_named(LogEvent.HA_EVENT_DROPPED)
    assert {event.fields["error_type"] for event in failures} == {"LookupError"}
    assert "a bug in a listener" not in repr(harness.telemetry.events)


async def test_events_are_not_delivered_to_a_listener_that_unsubscribed(harness: Harness) -> None:
    heard: list[HouseEvent] = []
    unsubscribe = harness.link.listen(heard.append)

    async with harness.running():
        unsubscribe()
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

    assert state_changes(heard) == []
