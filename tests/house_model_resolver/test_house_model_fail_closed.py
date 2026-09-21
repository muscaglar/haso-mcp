"""The mirror fails closed: a picture that may be stale, or an overtaken load, is never served."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from haso_house.domain import EntityId, FetchRegistries, FetchStates, HaRequest, InvalidValueError
from haso_house.house_model import REGISTRY_QUIET_S, HouseModel
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    LogLevel,
    MetricName,
    SpanName,
    SyncResult,
    UnsyncCause,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, FakeHouse, RecordingTelemetry
from tests.house_model_resolver.rig import MirrorRunner, TappedLink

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


def test_the_mirror_is_a_house_view(model: HouseModel) -> None:
    view: HouseView = model

    assert not view.is_synced


def test_a_load_must_be_given_some_time(
    link: FakeHaLink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    with pytest.raises(InvalidValueError):
        HouseModel(link, clock, telemetry, sync_timeout_s=0)


def test_nothing_is_served_before_the_first_sync(model: HouseModel, link: FakeHaLink) -> None:
    assert link.connection_id is not None, "the link being up is not enough"

    _assert_nothing_is_served(model)


async def test_nothing_is_served_while_the_first_load_is_still_in_flight(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.hold(FetchStates)

    await runner.start(model)

    assert link.asked == [FetchRegistries(), FetchStates()], "registries are in, states are not"
    _assert_nothing_is_served(model)
    link.release(FetchStates)
    await clock.settle()
    assert model.snapshot().generation == 1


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


async def test_nothing_is_served_between_link_up_and_the_completed_resync(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)
    link.disconnect()
    link.hold(FetchRegistries)

    link.reconnect()
    await clock.settle()

    assert link.connection_id == "fake-connection-2"
    _assert_nothing_is_served(model)
    link.release(FetchRegistries)
    await clock.settle()
    assert model.snapshot().connection_id == "fake-connection-2"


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


async def test_a_failed_load_stays_unsynced_and_is_retried_at_once_on_the_next_link_up(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.fail_next(FetchRegistries, HaRequestTimeoutError("no reply"))
    await runner.start(model)
    _assert_nothing_is_served(model)

    link.disconnect()
    link.reconnect()
    await clock.settle()  # no time passes: a new connection does not wait for the back-off

    snapshot = model.snapshot()
    assert (snapshot.connection_id, snapshot.generation) == ("fake-connection-2", 1)
    assert link.asked == [FetchRegistries(), FetchRegistries(), FetchStates()]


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


async def test_a_load_that_gets_no_reply_fails_when_its_time_is_up(
    link: FakeHaLink, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    model = HouseModel(link, clock, telemetry, sync_timeout_s=4.0)
    link.hold(FetchRegistries)
    await runner.start(model)

    await clock.advance(3)
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED) == []
    await clock.advance(1)

    assert link.timeouts == [4.0]
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED)[0].fields == {
        "error_type": "HaRequestTimeoutError"
    }
    _assert_nothing_is_served(model)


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
#
# On a real connection the receive loop can read the reply to a load and then, before the task
# that asked gets to run, read a close, a new connection or a registry change. `TappedLink` lets a
# test act in exactly that moment. Each test guards one reason for a load to be dropped: stop
# counting that reason in `HouseModel` and the test goes red.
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


def _behind_the_first_reply_to(
    kind: type[HaRequest[object]], link: TappedLink, act: Callable[[], object]
) -> None:
    """Have `act` happen once: after the link read that reply, before the mirror sees it."""

    def hook(request: HaRequest[object]) -> None:
        if isinstance(request, kind):
            link.after_reply = None
            act()

    link.after_reply = hook


async def test_a_load_overtaken_by_a_registry_change_is_never_served(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    link.hold(FetchStates)
    await runner.start(model)  # the first load has read the registries and waits for states
    link.house.rename(Elm.kitchen_ceiling, PENDANT)  # ... which makes those registries history

    link.release(FetchStates)
    await clock.settle()

    _assert_nothing_is_served(model)
    _assert_the_load_left_no_trace(telemetry)
    await clock.advance(REGISTRY_QUIET_S)
    snapshot = model.snapshot()
    assert snapshot.entity(PENDANT) is not None
    assert snapshot.entity(Elm.kitchen_ceiling) is None
    assert snapshot.generation == 1, "only a load that was served counts as a generation"


async def test_a_load_whose_reply_was_overtaken_by_the_loss_of_the_link_is_never_served(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    inner = FakeHaLink(house, clock)
    link = TappedLink(inner)
    model = HouseModel(link, clock, telemetry)
    _behind_the_first_reply_to(FetchStates, link, inner.disconnect)

    await runner.start(model)

    assert inner.asked == [FetchRegistries(), FetchStates()], "the load did come back complete"
    _assert_nothing_is_served(model)  # ... over a connection that no longer exists
    _assert_the_load_left_no_trace(telemetry)


@pytest.mark.parametrize("says_goodbye", [True, False], ids=["link_down_then_up", "link_up_alone"])
async def test_a_load_over_the_previous_connection_is_never_served_on_the_new_one(
    house: FakeHouse,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
    says_goodbye: bool,
) -> None:
    inner = FakeHaLink(house, clock)
    link = TappedLink(inner)
    model = HouseModel(link, clock, telemetry)

    def a_new_connection_appears() -> None:
        if says_goodbye:
            inner.disconnect()
        inner.hold(FetchStates)  # keep the resync from completing
        inner.reconnect()

    _behind_the_first_reply_to(FetchStates, link, a_new_connection_appears)

    await runner.start(model)

    assert inner.connection_id == "fake-connection-2"
    assert inner.asked == [FetchRegistries(), FetchStates()] * 2, "the resync is under way"
    _assert_nothing_is_served(model)  # between LinkUp and the completed resync
    _assert_the_load_left_no_trace(telemetry)
    inner.release(FetchStates)
    await clock.settle()
    snapshot = model.snapshot()
    assert (snapshot.connection_id, snapshot.generation) == ("fake-connection-2", 1)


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


async def test_a_load_that_failed_after_it_was_overtaken_is_dropped_like_one_that_worked(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    inner = FakeHaLink(house, clock)
    link = TappedLink(inner)
    model = HouseModel(link, clock, telemetry)
    inner.fail_next(FetchStates, HaRequestFailedError("unknown_error"))
    _behind_the_first_reply_to(
        FetchRegistries, link, lambda: house.rename(Elm.kitchen_ceiling, PENDANT)
    )

    await runner.start(model)

    _assert_nothing_is_served(model)
    _assert_the_load_left_no_trace(telemetry)
    await clock.advance(REGISTRY_QUIET_S)
    assert model.snapshot().entity(PENDANT) is not None
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.FAILED) == 0
