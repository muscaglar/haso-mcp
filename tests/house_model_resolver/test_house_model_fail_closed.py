"""The mirror fails closed: a picture that may be stale, or an overtaken load, is never served."""

from __future__ import annotations

import pytest

from haso_house.domain import EntityId, FetchRegistries, FetchStates, InvalidValueError
from haso_house.house_model import REGISTRY_QUIET_S, HouseModel
from haso_house.ports import (
    HaRequestFailedError,
    HouseNotSyncedError,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
    SyncResult,
    UnsyncCause,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, RecordingTelemetry
from tests.house_model_resolver.rig import MirrorRunner

# ------------------------------------------------------------------------------------------------
# The mirror fails closed: a picture that might be out of date is never served.
#
# Each test here guards one rule. Take the rule out of `HouseModel` and that test goes red.
# ------------------------------------------------------------------------------------------------

PENDANT = EntityId("light.kitchen_pendant")


def _assert_nothing_is_served(model: HouseModel) -> None:
    assert not model.is_synced
    with pytest.raises(HouseNotSyncedError):
        model.snapshot()


def _unsync_causes(telemetry: RecordingTelemetry) -> list[object]:
    return [event.fields["cause"] for event in telemetry.events_named(LogEvent.HOUSE_UNSYNCED)]


def test_a_load_must_be_given_some_time(
    link: FakeHaLink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    with pytest.raises(InvalidValueError):
        HouseModel(link, clock, telemetry, sync_timeout_s=0)


async def test_nothing_is_served_once_the_link_is_down(
    model: HouseModel, link: FakeHaLink, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    await runner.start(model)
    assert model.snapshot().entity(Elm.kitchen_ceiling) is not None

    link.disconnect()

    _assert_nothing_is_served(model)  # at once: the listener itself stops the mirror serving
    assert _unsync_causes(telemetry) == [UnsyncCause.LINK_DOWN]
    assert telemetry.events_named(LogEvent.HOUSE_UNSYNCED)[0].level is LogLevel.WARNING
    assert telemetry.last(MetricName.HOUSE_ENTITIES) == 0


async def test_a_new_connection_stops_the_mirror_serving_even_if_no_link_down_was_seen(
    model: HouseModel, link: FakeHaLink, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    await runner.start(model)
    link.hold(FetchRegistries)

    link.reconnect()

    _assert_nothing_is_served(model)
    assert _unsync_causes(telemetry) == [UnsyncCause.LINK_DOWN]


async def test_a_registry_change_stops_the_mirror_serving_until_the_reload_is_complete(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)
    link.hold(FetchStates)

    link.house.rename(Elm.kitchen_ceiling, PENDANT)

    _assert_nothing_is_served(model)  # at once: the old picture predates the rename
    assert _unsync_causes(telemetry) == [UnsyncCause.REGISTRY_CHANGED]
    await clock.advance(REGISTRY_QUIET_S)
    assert link.asked[-2:] == [FetchRegistries(), FetchStates()], "the reload is under way"
    _assert_nothing_is_served(model)  # and registries alone are still only half a picture
    link.release(FetchStates)
    await clock.settle()
    assert model.snapshot().entity(PENDANT) is not None


async def test_a_half_loaded_house_is_never_served(
    model: HouseModel, link: FakeHaLink, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link.fail_next(FetchStates, HaRequestFailedError("unknown_error"))

    await runner.start(model)

    assert link.asked == [FetchRegistries(), FetchStates()], "the registries did load"
    _assert_nothing_is_served(model)
    (failed,) = telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED)
    assert failed.level is LogLevel.ERROR
    assert failed.fields == {"error_type": "HaRequestFailedError"}
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.FAILED) == 1
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.OK) == 0
    (span,) = telemetry.spans_named(SpanName.HOUSE_SYNC)
    assert span.attributes == {"result": SyncResult.FAILED}
    assert span.finished


async def test_an_unexpected_error_while_loading_is_a_failed_sync_not_a_dead_mirror(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    link.fail_next(FetchRegistries, KeyError("a reply nobody could decode"))

    task = await runner.start(model)

    _assert_nothing_is_served(model)
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED)[0].fields == {
        "error_type": "KeyError"
    }
    assert not task.done(), "the mirror is still listening"
    link.reconnect()
    await clock.settle()
    assert model.is_synced


async def test_the_two_requests_of_a_load_share_one_time_budget(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.hold(FetchRegistries)
    await runner.start(model)

    await clock.advance(6)
    link.release(FetchRegistries)
    await clock.settle()

    assert link.timeouts == [10.0, 4.0]
    assert model.is_synced


async def test_a_mirror_that_is_no_longer_running_serves_nothing(
    model: HouseModel, runner: MirrorRunner
) -> None:
    task = await runner.start(model)
    assert model.is_synced

    await runner.stop(task)

    _assert_nothing_is_served(model)  # nobody would tell it about a rename any more


# ------------------------------------------------------------------------------------------------
# A load that was overtaken is worthless: what it brought back may predate what overtook it.
# ------------------------------------------------------------------------------------------------


def _assert_the_load_left_no_trace(telemetry: RecordingTelemetry) -> None:
    """An overtaken load neither finished nor failed; it is counted and traced as superseded."""
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FINISHED) == []
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED) == []
    assert telemetry.total(MetricName.HOUSE_SYNCS) == 1
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.SUPERSEDED) == 1
    first_load = telemetry.spans_named(SpanName.HOUSE_SYNC)[0]
    assert (first_load.finished, first_load.attributes) == (
        True,
        {"result": SyncResult.SUPERSEDED},
    )


async def test_a_connection_lost_in_the_middle_of_a_load_serves_nothing_and_is_not_a_failed_sync(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    link.hold(FetchStates)
    await runner.start(model)

    link.disconnect()
    await clock.settle()

    _assert_nothing_is_served(model)
    _assert_the_load_left_no_trace(telemetry)  # the link reports its own loss; nobody is paged
    assert telemetry.events == [], "it never served, so it did not STOP serving either"
    assert clock.sleepers == 0, "and there is nothing to retry: the next LinkUp asks again"
    link.release(FetchStates)
    link.reconnect()
    await clock.settle()
    assert model.snapshot().connection_id == "fake-connection-2"
