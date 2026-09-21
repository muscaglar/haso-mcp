"""OperatorHa reads diagnostics with an operator's patience, and changes nothing."""

from __future__ import annotations

import asyncio

import pytest

from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchLogbook,
    FetchSystemLog,
)
from haso_house.ha.operator_ha import OperatorHa
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
)
from haso_house.testing.elm_cottage import Elm, elm_cottage
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from tests.ha_facades.voice_rig import last_hour


def _operator() -> tuple[OperatorHa, FakeHaLink, FakeClock]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    return OperatorHa(link), link, clock


async def test_every_read_is_answered_and_gets_fifteen_seconds() -> None:
    operator, link, clock = _operator()
    link.house.recorder.log_problem(clock.now(), "components.demo", "something broke")
    window = last_hour(clock, Elm.kitchen_temperature)

    history = await operator.history(window)
    logbook = await operator.logbook(window)
    system_log = await operator.system_log()

    assert [sample.state for sample in history] == ["20.5"]
    assert [line.entity_id for line in logbook] == [Elm.kitchen_temperature]
    assert [entry.source for entry in system_log] == ["components.demo"]
    assert link.asked == [FetchHistory(window), FetchLogbook(window), FetchSystemLog()]
    assert link.timeouts == [15.0, 15.0, 15.0]


async def test_a_held_history_read_times_out_after_fifteen_virtual_seconds_not_three() -> None:
    operator, link, clock = _operator()
    link.hold(FetchHistory)
    read = asyncio.ensure_future(operator.history(last_hour(clock, Elm.kitchen_temperature)))

    await clock.advance(3)
    assert not read.done(), "three seconds are a voice client's budget, not an operator's"
    await clock.advance(11.9)
    assert not read.done()
    await clock.advance(0.1)

    assert read.done()
    with pytest.raises(HaRequestTimeoutError):
        await read


async def test_the_budget_can_be_set_by_the_composition_root() -> None:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)

    await OperatorHa(link, read_timeout_s=30.0).system_log()

    assert link.timeouts == [30.0]


async def test_operator_reads_do_not_queue_behind_each_other() -> None:
    operator, link, clock = _operator()
    link.hold(FetchHistory)
    window = last_hour(clock, Elm.kitchen_temperature)
    reads = [asyncio.ensure_future(operator.history(window)) for _ in range(2)]

    await clock.settle()
    assert len(link.asked) == 2

    link.release(FetchHistory)
    assert [len(await read) for read in reads] == [1, 1]


async def test_a_refusal_by_home_assistant_reaches_the_caller_with_its_code() -> None:
    operator, link, _ = _operator()
    link.fail_next(FetchSystemLog, HaRequestFailedError("unauthorized"))

    with pytest.raises(HaRequestFailedError) as refused:
        await operator.system_log()

    assert refused.value.code == "unauthorized"


async def test_a_lost_connection_reaches_the_caller() -> None:
    operator, link, clock = _operator()
    link.disconnect()

    with pytest.raises(HouseUnavailableError):
        await operator.logbook(last_hour(clock, Elm.kitchen_temperature))


async def test_nothing_an_operator_can_do_changes_the_house() -> None:
    operator, link, clock = _operator()
    window = last_hour(clock, Elm.front_door)
    before = link.house.states()

    await operator.history(window)
    await operator.logbook(window)
    await operator.system_log()

    assert not [request for request in link.asked if isinstance(request, CallService)]
    assert link.service_calls == ()
    assert link.house.states() == before
