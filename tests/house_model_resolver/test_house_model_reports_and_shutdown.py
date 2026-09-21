"""What the mirror reports about itself, and how it shuts down."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import pytest

from haso_house.domain.ha_requests import FetchRegistries, FetchStates
from haso_house.domain.ids import EntityId
from haso_house.house_model import REGISTRY_QUIET_S, RETRY_FIRST_S, HouseModel
from haso_house.ports.actuation_path import HouseNotSyncedError
from haso_house.ports.ha_link import HaRequestFailedError
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_labels import SyncResult
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.house_model_resolver.mirror_runner import MirrorRunner
from tests.house_model_resolver.tapped_link import TappedLink

PENDANT = EntityId("light.kitchen_pendant")
FULL_LOAD = [FetchRegistries(), FetchStates()]


async def test_a_finished_sync_is_reported_with_counts_and_never_with_names(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    entities = len(link.house.registries().entities)
    link.hold(FetchStates)
    await runner.start(model)
    await clock.advance(0.25)
    link.release(FetchStates)
    await clock.settle()

    (finished,) = telemetry.events_named(LogEvent.HOUSE_SYNC_FINISHED)
    assert finished.level is LogLevel.INFO
    assert finished.fields == {
        "generation": 1,
        "entities": entities,
        "areas": 5,
        "duration_ms": 250.0,
    }
    (span,) = telemetry.spans_named(SpanName.HOUSE_SYNC)
    assert span.attributes == {"result": SyncResult.OK, "generation": 1, "entities": entities}
    assert span.parent is None, "a sync is background work: a root span"
    assert span.finished
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.OK) == 1
    assert telemetry.last(MetricName.HOUSE_ENTITIES) == entities
    assert telemetry.last(MetricName.HOUSE_SNAPSHOT_AGE) == 0.0
    assert telemetry.at_or_above(LogLevel.WARNING) == []


async def test_the_age_of_the_picture_is_reported_whenever_one_is_taken(
    model: HouseModel, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    await runner.start(model)
    await clock.advance(90)

    model.snapshot()

    assert telemetry.last(MetricName.HOUSE_SNAPSHOT_AGE) == 90.0


async def test_the_age_of_the_last_good_picture_keeps_growing_while_nothing_is_served(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)
    link.disconnect()
    await clock.advance(6 * 3600)

    with pytest.raises(HouseNotSyncedError):
        model.snapshot()

    assert telemetry.last(MetricName.HOUSE_SNAPSHOT_AGE) == 6 * 3600.0, (
        "an alert on the age of the picture has to fire exactly when there is none to serve"
    )


async def test_no_age_is_reported_before_there_has_ever_been_a_picture(
    model: HouseModel, telemetry: RecordingTelemetry
) -> None:
    with pytest.raises(HouseNotSyncedError):
        model.snapshot()

    assert telemetry.last(MetricName.HOUSE_SNAPSHOT_AGE) is None


async def test_every_failed_reload_moves_the_age_even_when_nobody_asks_for_a_picture(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)
    link.fail_next(FetchRegistries, HaRequestFailedError("unknown_error"), times=2)

    link.house.rename(Elm.kitchen_ceiling, PENDANT)
    await clock.advance(REGISTRY_QUIET_S + RETRY_FIRST_S)

    assert len(telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED)) == 2
    assert telemetry.last(MetricName.HOUSE_SNAPSHOT_AGE) == REGISTRY_QUIET_S + RETRY_FIRST_S


async def test_the_mirror_says_why_it_stopped_serving_once_and_not_again(
    model: HouseModel, link: FakeHaLink, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    await runner.start(model)

    link.disconnect()
    link.disconnect()

    assert len(telemetry.events_named(LogEvent.HOUSE_UNSYNCED)) == 1


async def test_nothing_the_mirror_reports_can_hold_an_entity_or_an_area(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)
    link.house.set_state(Elm.kitchen_ceiling, "on")
    link.house.rename(Elm.kitchen_ceiling, PENDANT)
    link.fail_next(FetchStates, KeyError(Elm.front_door))
    link.disconnect()
    link.reconnect()
    await clock.advance(REGISTRY_QUIET_S + RETRY_FIRST_S)
    assert model.is_synced, "unsynced twice, failed once, synced twice: every kind of report"

    reported: list[Mapping[str, object]] = [event.fields for event in telemetry.events]
    reported += [span.attributes for span in telemetry.spans]
    texts = [value for fields in reported for value in fields.values() if type(value) is str]
    assert texts == ["KeyError"], "the only free text is the class name of an error"


async def test_cancelling_run_removes_the_listener_and_leaves_no_task_behind(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    inner = FakeHaLink(house, clock)
    link = TappedLink(inner)
    task = await runner.start(HouseModel(link, clock, telemetry))
    assert link.listener_count == 1

    await runner.stop(task)

    assert link.listener_count == 0
    house.rename(Elm.kitchen_ceiling, PENDANT)
    inner.disconnect()
    inner.reconnect()
    await clock.settle()
    assert inner.asked == FULL_LOAD, "nobody is listening any more"
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert clock.sleepers == 0


async def test_cancelling_run_in_the_middle_of_a_load_cleans_up_and_is_not_a_failure(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    inner = FakeHaLink(house, clock)
    link = TappedLink(inner)
    inner.hold(FetchRegistries)
    task = await runner.start(HouseModel(link, clock, telemetry))
    assert clock.sleepers == 1, "the held request is waiting for its reply"

    await runner.stop(task)

    assert task.cancelled()
    assert link.listener_count == 0
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert clock.sleepers == 0
    (span,) = telemetry.spans_named(SpanName.HOUSE_SYNC)
    assert (span.finished, span.error_type, span.attributes) == (True, None, {})
    assert telemetry.events == []
    assert telemetry.total(MetricName.HOUSE_SYNCS) == 0


async def test_a_mirror_can_be_run_again_after_it_was_stopped(
    model: HouseModel, link: FakeHaLink, runner: MirrorRunner
) -> None:
    await runner.stop(await runner.start(model))

    await runner.start(model)

    assert model.snapshot().generation == 2
    assert link.asked == FULL_LOAD * 2
