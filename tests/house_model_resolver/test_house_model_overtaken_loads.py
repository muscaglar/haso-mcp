"""A load that was overtaken is worthless: what it brought back may predate what overtook it.

On a real connection the receive loop can read the reply to a load and then, before the task
that asked gets to run, read a close, a new connection or a registry change. `TappedLink` lets a
test act in exactly that moment. Each test guards one reason for a load to be dropped: stop
counting that reason in `HouseModel` and the test goes red.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from haso_house.domain.ha_requests import FetchRegistries, FetchStates, HaRequest
from haso_house.domain.ids import EntityId
from haso_house.house_model import REGISTRY_QUIET_S, HouseModel
from haso_house.ports.actuation_path import HouseNotSyncedError
from haso_house.ports.ha_link import HaRequestFailedError
from haso_house.ports.telemetry_events import LogEvent, SpanName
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


def _assert_nothing_is_served(model: HouseModel) -> None:
    assert not model.is_synced
    with pytest.raises(HouseNotSyncedError):
        model.snapshot()


def _assert_the_load_left_no_trace(telemetry: RecordingTelemetry) -> None:
    """An overtaken load neither finished nor failed; its span closes without a result."""
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FINISHED) == []
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED) == []
    assert telemetry.total(MetricName.HOUSE_SYNCS) == 0
    first_load = telemetry.spans_named(SpanName.HOUSE_SYNC)[0]
    assert (first_load.finished, first_load.attributes) == (True, {})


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
