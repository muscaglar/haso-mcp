"""Expiry reporting: a gauge per client, and a warning before a client's last key runs out."""

from __future__ import annotations

import math
from datetime import timedelta

from haso_house.domain.client_keys import ClientEntry, ClientsDocument
from haso_house.keys import EXPIRY_WARNING_DAYS, WARNING_REPEAT_S, KeyRegistry
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import client_entry, clients_document
from haso_house.testing.elm_cottage import elm_clients, kitchen_node, lounge_node
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.memory_stores import InMemoryKeySource
from haso_house.testing.recording_telemetry import RecordingTelemetry

DAYS_LEFT = MetricName.KEY_DAYS_UNTIL_EXPIRY


def in_days(days: float) -> timedelta:
    return timedelta(days=days)


def kitchen_expiring_in(*days: float | None) -> ClientEntry:
    """The kitchen node with one key per figure; None stands for a key that never expires."""
    keys = tuple(
        client_entry(
            kitchen_node(),
            f"key-{at}",
            not_after=None if left is None else ELM_EPOCH + in_days(left),
        ).keys[0]
        for at, left in enumerate(days)
    )
    return ClientEntry(kitchen_node(), keys)


async def loaded(
    document: ClientsDocument,
) -> tuple[KeyRegistry, InMemoryKeySource, FakeClock, RecordingTelemetry]:
    source, clock, telemetry = InMemoryKeySource(document), FakeClock(), RecordingTelemetry()
    registry = KeyRegistry(source, clock, telemetry)
    await registry.reload()
    return registry, source, clock, telemetry


def warnings_of(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    events = telemetry.events_named(LogEvent.KEYS_EXPIRING)
    assert all(event.level is LogLevel.WARNING for event in events)
    return [(event.fields["key_owner"], event.fields["days_left"]) for event in events]


async def test_a_key_that_expires_within_a_fortnight_is_warned_about_at_load() -> None:
    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))

    assert warnings_of(telemetry) == [("kitchen-node", 10.0)]
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == 10.0


async def test_the_warning_starts_at_exactly_fourteen_days() -> None:
    just_outside = clients_document(kitchen_expiring_in(EXPIRY_WARNING_DAYS + 0.01))
    on_the_line = clients_document(kitchen_expiring_in(EXPIRY_WARNING_DAYS))

    _, _, _, quiet = await loaded(just_outside)
    _, _, _, warned = await loaded(on_the_line)

    assert warnings_of(quiet) == []
    assert quiet.last(DAYS_LEFT, client_id="kitchen-node") == 14.01
    assert warnings_of(warned) == [("kitchen-node", 14.0)]


async def test_a_rotation_under_way_does_not_warn_because_the_longest_lived_key_counts() -> None:
    _, _, _, open_ended = await loaded(clients_document(kitchen_expiring_in(3, None)))
    _, _, _, both_end = await loaded(clients_document(kitchen_expiring_in(3, 200)))
    _, _, _, both_soon = await loaded(clients_document(kitchen_expiring_in(9, 3)))

    assert warnings_of(open_ended) == []
    assert open_ended.last(DAYS_LEFT, client_id="kitchen-node") == math.inf
    assert warnings_of(both_end) == []
    assert both_end.last(DAYS_LEFT, client_id="kitchen-node") == 200.0
    assert warnings_of(both_soon) == [("kitchen-node", 9.0)]


async def test_a_client_whose_keys_never_expire_reports_infinity_and_no_warning() -> None:
    _, _, _, telemetry = await loaded(elm_clients())

    assert warnings_of(telemetry) == []
    for entry in elm_clients().entries:
        assert telemetry.last(DAYS_LEFT, client_id=entry.client.client_id) == math.inf


async def test_a_client_without_any_key_has_nothing_that_can_expire() -> None:
    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in()))

    assert warnings_of(telemetry) == []
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == math.inf


async def test_a_last_key_that_already_expired_is_warned_about_with_negative_days() -> None:
    _, _, _, telemetry = await loaded(clients_document(kitchen_expiring_in(-2.5)))

    assert warnings_of(telemetry) == [("kitchen-node", -2.5)]
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == -2.5


async def test_the_poll_keeps_the_gauge_current_and_repeats_the_warning_once_a_day() -> None:
    registry, _, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))

    for _ in range(3):  # three polls, five seconds apart
        await clock.advance(5)
        assert await registry.reload_if_changed() is False
    assert warnings_of(telemetry) == [("kitchen-node", 10.0)]

    await clock.advance(WARNING_REPEAT_S / 2 - 15)
    await registry.reload_if_changed()
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == 9.5
    assert warnings_of(telemetry) == [("kitchen-node", 10.0)]

    await clock.advance(WARNING_REPEAT_S / 2)
    await registry.reload_if_changed()
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == 9.0
    assert warnings_of(telemetry) == [("kitchen-node", 10.0), ("kitchen-node", 9.0)]


async def test_a_key_that_comes_into_the_fortnight_while_the_server_runs_is_warned_about() -> None:
    registry, _, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(15.5)))
    assert warnings_of(telemetry) == []

    for _ in range(2):
        await clock.advance(WARNING_REPEAT_S)
        await registry.reload_if_changed()

    assert warnings_of(telemetry) == [("kitchen-node", 13.5)]


async def test_a_reload_warns_again_at_once() -> None:
    registry, source, _, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))

    source.replace(clients_document(kitchen_expiring_in(10), serial=2))
    await registry.reload_if_changed()

    assert warnings_of(telemetry) == [("kitchen-node", 10.0), ("kitchen-node", 10.0)]


async def test_a_client_that_left_the_document_stops_reporting_a_finite_figure() -> None:
    # Its last gauge value would otherwise stand forever and keep an expiry alert firing.
    lounge = client_entry(lounge_node(), "lounge-key")
    registry, source, _, telemetry = await loaded(clients_document(kitchen_expiring_in(3), lounge))
    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == 3.0

    source.replace(clients_document(lounge, serial=2))
    await registry.reload()
    gauges_after_the_reload = len(telemetry.metrics)
    await registry.reload_if_changed()

    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == math.inf
    assert len(telemetry.metrics) == gauges_after_the_reload + 1  # the lounge alone, from now on


async def test_a_failing_poll_still_keeps_the_gauge_current() -> None:
    registry, source, clock, telemetry = await loaded(clients_document(kitchen_expiring_in(10)))
    source.failing = True

    await clock.advance(86_400)
    assert await registry.reload_if_changed() is False

    assert telemetry.last(DAYS_LEFT, client_id="kitchen-node") == 9.0
