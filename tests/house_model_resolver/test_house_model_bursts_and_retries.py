"""When the mirror starts a load: once per burst of registry changes, and again after a failure.

A full load is the heaviest thing this server asks of Home Assistant, and Home Assistant changes
its registries in bursts exactly when it is busiest. And a load that failed while the link stayed
up has nobody to ask for the next one, so the mirror has to try again by itself.
"""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain import EntityId, FetchRegistries, FetchStates
from haso_house.house_model import REGISTRY_QUIET_S, RETRY_FIRST_S, HouseModel
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseUnavailableError,
    LogEvent,
    MetricName,
    SpanName,
    SyncResult,
)
from haso_house.testing import (
    Elm,
    FakeClock,
    FakeHaLink,
    FakeHouse,
    RecordingTelemetry,
    make_entity,
)
from tests.house_model_resolver.rig import MirrorRunner

PENDANT = EntityId("light.kitchen_pendant")
FULL_LOAD = [FetchRegistries(), FetchStates()]
BROKEN = HaRequestFailedError("unknown_error")


def _touch_a_registry(house: FakeHouse) -> None:
    """Fire one registry change, as an integration that is being set up does by the dozen."""
    house.update_entity(house.registries().entities[0])


async def _overtake_one_load(link: FakeHaLink, clock: FakeClock) -> None:
    """Have the registries move again while a reload still waits for its states."""
    link.hold(FetchStates)
    _touch_a_registry(link.house)
    await clock.advance(REGISTRY_QUIET_S)  # quiet: a load starts, and waits for its states
    _touch_a_registry(link.house)  # ...and the registries move again before they are back
    link.release(FetchStates)
    await clock.settle()


def _starved(telemetry: RecordingTelemetry) -> list[object]:
    return [event.fields for event in telemetry.events_named(LogEvent.HOUSE_SYNC_STARVED)]


async def test_a_single_registry_change_is_reloaded_once_the_registries_are_quiet(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)

    house.rename(Elm.kitchen_ceiling, PENDANT)
    await clock.advance(REGISTRY_QUIET_S / 2)

    assert link.asked == FULL_LOAD, "more changes may be on their way: not yet"
    assert not model.is_synced, "but the old picture is gone all the same"
    await clock.advance(REGISTRY_QUIET_S / 2)
    assert link.asked == FULL_LOAD * 2
    assert model.snapshot().entity(PENDANT) is not None


async def test_a_burst_of_registry_changes_costs_one_reload_not_one_each(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)

    house.rename(Elm.kitchen_ceiling, PENDANT)
    house.rename(PENDANT, EntityId("light.kitchen_chandelier"))
    house.rename(EntityId("light.kitchen_chandelier"), PENDANT)
    await clock.advance(REGISTRY_QUIET_S)

    assert link.asked == FULL_LOAD * 2
    assert model.snapshot().entity(PENDANT) is not None


async def test_registry_changes_spread_over_seconds_still_cost_one_reload(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)

    for _ in range(12):  # three seconds of changes, four a second
        _touch_a_registry(link.house)
        await clock.advance(0.25)
        assert not model.is_synced, "nothing is served while the registries are moving"

    assert link.asked == FULL_LOAD, "and Home Assistant is not asked for anything meanwhile"
    await clock.advance(REGISTRY_QUIET_S)
    assert link.asked == FULL_LOAD * 2
    assert model.is_synced
    assert len(telemetry.spans_named(SpanName.HOUSE_SYNC)) == 2, "no load was started and dropped"


async def test_a_burst_that_does_not_end_is_waited_out_for_five_seconds_at_most(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    """The fake link answers in no time, so no change can land inside these loads."""
    await runner.start(model)

    for _ in range(40):  # ten seconds of changes, four a second
        _touch_a_registry(house)
        await clock.advance(0.25)

    assert link.asked == FULL_LOAD * 3, "the first load, then one every five seconds: not 41"
    assert model.is_synced


async def test_the_cap_bounds_the_wait_not_the_outcome_a_change_inside_every_load_starves_it(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    """The price of failing closed: registries that change faster than a load takes."""
    await runner.start(model)

    for _ in range(4):
        await _overtake_one_load(link, clock)
        assert not model.is_synced

    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.SUPERSEDED) == 4
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.OK) == 1, "the first load only"
    assert _starved(telemetry) == [{"consecutive": 3}], "said once, at the third"


async def test_starved_means_in_a_row_and_a_house_that_starves_again_is_reported_again(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    """An operator alerts on this event: a busy evening must not raise it, a second outage must."""
    await runner.start(model)

    for overtaken in (2, 1):  # three loads dropped in all, with a good one in between
        for _ in range(overtaken):
            await _overtake_one_load(link, clock)
        await clock.advance(REGISTRY_QUIET_S)
        assert model.is_synced, "the registries went quiet, so this load was served"
    assert _starved(telemetry) == [], "never three in a row: the mirror kept recovering"

    for _ in range(2):  # and two starvations, each three in a row, with a recovery in between
        for _ in range(3):
            await _overtake_one_load(link, clock)
        await clock.advance(REGISTRY_QUIET_S)
        assert model.is_synced
    assert _starved(telemetry) == [{"consecutive": 3}] * 2


async def test_a_new_connection_in_the_middle_of_a_burst_waits_for_the_burst_too(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)

    _touch_a_registry(house)
    link.reconnect()
    await clock.settle()

    assert link.asked == FULL_LOAD, "Home Assistant has just started: its registries are moving"
    await clock.advance(REGISTRY_QUIET_S)
    assert link.asked == FULL_LOAD * 2
    assert model.snapshot().connection_id == "fake-connection-2"


async def test_a_load_that_failed_while_the_link_stayed_up_is_retried_with_a_growing_wait(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    link.fail_next(FetchRegistries, HaRequestTimeoutError("no reply"), times=3)
    await runner.start(model)

    asked_after = {}
    for second in range(1, 15):
        await clock.advance(1)
        asked_after[second] = len(link.asked)

    assert (asked_after[1], asked_after[2]) == (1, 2), "the first retry comes after two seconds"
    assert (asked_after[5], asked_after[6]) == (2, 3), "the second after four more"
    assert (asked_after[13], asked_after[14]) == (3, 5), "the third after eight more, and it works"
    assert model.snapshot().generation == 1
    assert telemetry.total(MetricName.HOUSE_SYNCS, result=SyncResult.FAILED) == 3
    assert clock.sleepers == 0, "a mirror that serves has nothing left to retry"


async def test_the_wait_between_retries_stops_growing_at_a_minute(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.fail_next(FetchRegistries, BROKEN, times=50)
    await runner.start(model)

    waits: list[int] = []
    for _ in range(8):
        asked, waited = len(link.asked), 0
        while len(link.asked) == asked and waited < 120:  # a mirror that died fails, not spins
            await clock.advance(1)
            waited += 1
        waits.append(waited)

    assert waits == [2, 4, 8, 16, 32, 60, 60, 60]
    assert not model.is_synced


async def test_news_from_the_link_ends_the_wait_and_starts_the_back_off_again(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.fail_next(FetchRegistries, BROKEN, times=3)
    await runner.start(model)
    await clock.advance(RETRY_FIRST_S)
    assert len(link.asked) == 2, "failed twice: the next retry is four seconds away"

    link.reconnect()
    await clock.settle()

    assert len(link.asked) == 3, "a new connection is loaded at once, whatever the back-off says"
    await clock.advance(RETRY_FIRST_S)
    assert model.is_synced, "and after news from the link the back-off starts from the beginning"


async def test_a_load_that_timed_out_on_a_healthy_link_does_not_leave_the_house_unavailable(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.hold(FetchRegistries)  # Home Assistant accepted the connection but is too busy to answer
    await runner.start(model)
    await clock.advance(10)
    link.release(FetchRegistries)
    assert not model.is_synced

    await clock.advance(RETRY_FIRST_S)

    snapshot = model.snapshot()
    assert (snapshot.connection_id, snapshot.generation) == ("fake-connection-1", 1), (
        "nobody had to bounce the connection or touch a registry"
    )


async def test_nothing_is_retried_into_a_link_that_went_down(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.fail_next(FetchRegistries, BROKEN)
    await runner.start(model)

    link.disconnect()
    await clock.advance(3600)

    assert link.asked == [FetchRegistries()]
    assert clock.sleepers == 0, "no timer keeps ticking: the next LinkUp is what the mirror awaits"
    link.reconnect()
    await clock.settle()
    assert model.is_synced


async def test_a_load_that_lost_its_connection_is_the_links_failure_to_report_not_the_mirrors(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    # A real link fails the request first and announces LinkDown a moment later.
    link.fail_next(FetchStates, HouseUnavailableError("the connection dropped mid-request"))

    await runner.start(model)

    with pytest.raises(HouseNotSyncedError):
        model.snapshot()
    assert telemetry.events == [], "the link has said it is down; that is not a second error"
    assert telemetry.total(MetricName.HOUSE_SYNCS) == 0
    assert telemetry.spans_named(SpanName.HOUSE_SYNC)[0].attributes == {}
    await clock.advance(RETRY_FIRST_S)
    assert model.is_synced, "still retried, in case no LinkUp follows after all"


@pytest.mark.parametrize("waiting_for", ["a_retry", "a_burst_to_pass"])
async def test_cancelling_run_while_it_waits_leaves_no_task_and_no_timer_behind(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner, waiting_for: str
) -> None:
    if waiting_for == "a_retry":
        link.fail_next(FetchRegistries, BROKEN)
    task = await runner.start(model)
    if waiting_for == "a_burst_to_pass":
        _touch_a_registry(link.house)
        await clock.settle()
    assert clock.sleepers == 1

    await runner.stop(task)

    assert task.cancelled()
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert clock.sleepers == 0


async def test_an_entity_whose_first_state_arrives_late_is_loaded_while_the_mirror_keeps_serving(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    # Home Assistant has only just started: an integration loads, and NO registry event follows.
    await runner.start(model)

    house.appear(make_entity(PENDANT, area="kitchen"), "off")
    await clock.advance(REGISTRY_QUIET_S / 2)

    assert model.is_synced, "integrations trickle in for a minute: no service is refused for that"
    assert link.asked == FULL_LOAD, "and they come in bursts: not yet"
    await clock.advance(REGISTRY_QUIET_S / 2)
    assert link.asked == FULL_LOAD * 2
    assert model.snapshot().entity(PENDANT) is not None


async def test_a_state_change_during_a_reload_that_fails_is_not_lost_from_what_is_served(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)
    link.hold(FetchRegistries)
    house.appear(make_entity(PENDANT, area="kitchen"), "off")
    await clock.advance(REGISTRY_QUIET_S)  # the reload is in flight, and will never be answered

    house.set_state(Elm.kitchen_ceiling, "on")

    assert _state_of(model, Elm.kitchen_ceiling) == "on"
    await clock.advance(10.0)  # the reload runs out of time
    assert _state_of(model, Elm.kitchen_ceiling) == "on", "the old picture is still the served one"


def _state_of(model: HouseModel, entity_id: EntityId) -> str | None:
    state = model.snapshot().state(entity_id)
    return None if state is None else state.state
