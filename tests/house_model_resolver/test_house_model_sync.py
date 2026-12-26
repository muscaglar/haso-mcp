"""The mirror keeps in step with the house, reports on itself, and shuts down cleanly."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import (
    EntityId,
    EventOrigin,
    FetchRegistries,
    FetchStates,
    HaRequest,
    StateChanged,
)
from haso_house.house_model import REGISTRY_QUIET_S, RETRY_FIRST_S, HouseModel
from haso_house.ports import (
    HaRequestFailedError,
    HouseNotSyncedError,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
    SyncResult,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, FakeHouse, RecordingTelemetry
from tests.house_model_resolver.rig import MirrorRunner, TappedLink

# ------------------------------------------------------------------------------------------------
# The mirror keeps in step with the house: state changes, also those that overtake a load.
# ------------------------------------------------------------------------------------------------

PENDANT = EntityId("light.kitchen_pendant")
FULL_LOAD = [FetchRegistries(), FetchStates()]


async def test_an_entity_that_disappears_loses_its_state_in_the_next_snapshot_only(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = TappedLink(FakeHaLink(house, clock))
    model = HouseModel(link, clock, telemetry)
    await runner.start(model)
    before = model.snapshot()
    last_state = before.state(Elm.kitchen_temperature)

    link.deliver(
        StateChanged(Elm.kitchen_temperature, last_state, None, clock.now(), EventOrigin.LOCAL)
    )

    assert model.snapshot().state(Elm.kitchen_temperature) is None
    assert model.snapshot().state(Elm.kitchen_ceiling) is not None
    assert before.state(Elm.kitchen_temperature) is last_state


async def test_state_changes_that_overtake_a_reply_are_all_applied_and_in_the_order_they_came(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = TappedLink(FakeHaLink(house, clock))
    model = HouseModel(link, clock, telemetry)

    def flick_the_lights_behind_the_reply(request: HaRequest[object]) -> None:
        if isinstance(request, FetchStates):  # the reply says both are "off"
            house.set_state(Elm.kitchen_ceiling, "on")
            house.set_state(Elm.lounge_lamp, "on")
            house.set_state(Elm.kitchen_ceiling, "off")

    link.after_reply = flick_the_lights_behind_the_reply

    await runner.start(model)

    snapshot = model.snapshot()
    ceiling, lamp = snapshot.state(Elm.kitchen_ceiling), snapshot.state(Elm.lounge_lamp)
    assert ceiling is not None
    assert lamp is not None
    assert ceiling.state == "off", "on, then off: the last word counts"
    assert lamp.state == "on", "every change that came is applied, not only the first or the last"


# ------------------------------------------------------------------------------------------------
# What the mirror reports about itself, and how it shuts down.
# ------------------------------------------------------------------------------------------------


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
        "unreadable": 0,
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
