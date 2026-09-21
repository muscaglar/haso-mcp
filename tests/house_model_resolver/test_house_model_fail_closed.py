"""The mirror fails closed: a picture that might be out of date is never served.

Each test here guards one rule. Take the rule out of `HouseModel` and that test goes red.
"""

from __future__ import annotations

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import FetchRegistries, FetchStates
from haso_house.domain.ids import EntityId
from haso_house.house_model import REGISTRY_QUIET_S, HouseModel
from haso_house.ports.actuation_path import HouseNotSyncedError, HouseView
from haso_house.ports.ha_link import HaRequestFailedError, HaRequestTimeoutError
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_labels import SyncResult, UnsyncCause
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.house_model_resolver.mirror_runner import MirrorRunner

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
