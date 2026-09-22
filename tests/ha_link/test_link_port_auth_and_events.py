"""The link keeps its credential to itself, says how privileged it is, and fans events out."""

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
from haso_house.ha import LinkSettings
from haso_house.ha import link as link_module
from haso_house.ports import LogEvent, LogLevel
from tests.ha_link.harness import (
    ELM_TOKEN,
    ELM_URL,
    SUPERVISOR_TOKEN,
    Harness,
    settings,
    state_changed_data,
)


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


WHO = "auth/current_user"


def current_user(*, is_admin: bool, is_owner: bool = False) -> JsonObject:
    """The reply as Home Assistant shapes it. Only the two flags may ever leave the codec."""
    return {
        "id": "elm-user-id-4f2a",
        "name": "Elm Cottage Owner",
        "is_admin": is_admin,
        "is_owner": is_owner,
        "credentials": [],
        "mfa_modules": [],
    }


def credential_warnings(harness: Harness) -> list[Any]:
    return harness.telemetry.events_named(LogEvent.HA_CREDENTIAL_ADMIN)


async def reconnected(harness: Harness) -> None:
    harness.transport.drop()
    await harness.clock.advance(1)
    await harness.until(lambda: harness.link.connection_id == "connection-2")


@pytest.mark.parametrize(
    ("reply", "is_admin", "is_owner"),
    [
        pytest.param(current_user(is_admin=True), True, False, id="an_administrator"),
        pytest.param(current_user(is_admin=True, is_owner=True), True, True, id="the_owner"),
        pytest.param(current_user(is_admin=False, is_owner=True), False, True, id="owner_alone"),
        # Each flag is read by itself: a reply that lost one of them still warns of the other.
        pytest.param({"name": "Elm Cottage Owner", "is_admin": True}, True, False, id="one_flag"),
    ],
)
async def test_an_administrators_token_is_warned_of_once_by_its_flags_and_never_by_name(
    harness: Harness, reply: JsonObject, is_admin: bool, is_owner: bool
) -> None:
    harness.transport.answer(WHO, reply)

    async with harness.running():
        await harness.until(lambda: credential_warnings(harness) != [])
        await reconnected(harness)

    (warned,) = credential_warnings(harness)
    assert warned.level is LogLevel.WARNING
    assert warned.fields == {"is_admin": is_admin, "is_owner": is_owner}
    assert harness.transport.sent_of(WHO) == [{"type": WHO, "id": 6}]  # once, and no credential
    recorded = everything_recorded(harness)
    assert "Elm Cottage Owner" not in recorded
    assert "elm-user-id" not in recorded


@pytest.mark.parametrize(
    "scripted",
    [
        pytest.param({"result": current_user(is_admin=False)}, id="the_dedicated_user_asked_for"),
        pytest.param({"error": "unauthorized"}, id="refused"),
        pytest.param({}, id="a_command_it_does_not_know"),
        pytest.param({"result": {"is_admin": "yes", "is_owner": 1}}, id="flags_not_booleans"),
        pytest.param({"result": ["not", "an", "object"]}, id="not_an_object"),
    ],
)
async def test_any_other_answer_about_the_token_is_silence_and_the_link_carries_on(
    harness: Harness, scripted: dict[str, Any]
) -> None:
    if "result" in scripted:
        harness.transport.answer(WHO, scripted["result"])
    elif "error" in scripted:
        harness.transport.fail(WHO, scripted["error"])
    harness.transport.answer("get_states", [])

    async with harness.running():
        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()

    assert len(harness.transport.sent_of(WHO)) == 1
    assert {event.level for event in harness.telemetry.events} <= {LogLevel.DEBUG, LogLevel.INFO}


async def test_no_answer_about_the_token_costs_nothing_and_the_next_connection_asks_again(
    harness: Harness,
) -> None:
    harness.transport.hold(WHO)
    harness.transport.answer("get_states", [])

    async with harness.running():
        assert await harness.link.ask(FetchStates(), timeout_s=3) == ()  # served while it waits
        await harness.clock.advance(10)  # the question gives up; the connection does not
        assert harness.link.connection_id == "connection-1"
        assert credential_warnings(harness) == []
        harness.transport.answer(WHO, current_user(is_admin=True))
        await reconnected(harness)
        await harness.until(lambda: credential_warnings(harness) != [])

    assert len(harness.transport.sent_of(WHO)) == 2


async def test_supervisor_mode_says_once_that_its_token_is_admin_equivalent_and_asks_nothing() -> (
    None
):
    harness = Harness(link_settings=settings("supervisor"))

    async with harness.running():
        await reconnected(harness)

    (said,) = harness.telemetry.events_named(LogEvent.HA_CREDENTIAL_SUPERVISOR)
    assert (said.level, said.fields) == (LogLevel.INFO, {})
    assert harness.transport.sent_of(WHO) == []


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


@pytest.mark.parametrize("unsubscribe_times", [1, 2])
async def test_a_listener_that_unsubscribed_hears_nothing_more_and_twice_is_harmless(
    harness: Harness, unsubscribe_times: int
) -> None:
    before_run: list[HouseEvent] = []
    while_up: list[HouseEvent] = []
    gone_at_once = harness.link.listen(before_run.append)
    for _ in range(unsubscribe_times):
        gone_at_once()

    async with harness.running():
        gone_later = harness.link.listen(while_up.append)
        for _ in range(unsubscribe_times):
            gone_later()
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        await harness.until(lambda: len(state_changes(harness.events)) == 1)

    assert before_run == []  # not even the link coming up
    assert while_up == []


async def test_a_listener_that_leaves_from_inside_its_callback_does_not_cost_the_next_one_the_event(
    harness: Harness,
) -> None:
    # A one-shot wait ("tell me about the next press") unsubscribes on the event it waited for.
    # The mirror, registered after it, must still hear THAT event, or it serves a stale house.
    heard_once: list[HouseEvent] = []
    mirror: list[HouseEvent] = []

    def one_shot(event: HouseEvent) -> None:
        heard_once.append(event)
        leave()

    async with harness.running():
        leave = harness.link.listen(one_shot)
        harness.link.listen(mirror.append)
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "off", "on"))
        harness.transport.push_event("state_changed", state_changed_data(BUTTON, "on", "off"))
        await harness.until(lambda: len(state_changes(harness.events)) == 2)

    assert len(heard_once) == 1
    assert [change.new_state and change.new_state.state for change in state_changes(mirror)] == [
        "on",
        "off",
    ]
