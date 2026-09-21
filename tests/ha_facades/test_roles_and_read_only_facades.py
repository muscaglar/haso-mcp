"""Each facade fits its role ports; OperatorHa only reads and WitnessHa only observes."""

from __future__ import annotations

import ast
import asyncio
import inspect
import textwrap

import pytest

from haso_house.domain import (
    CallService,
    EntityId,
    EventOrigin,
    FetchHistory,
    FetchLogbook,
    FetchState,
    FetchSystemLog,
    StateChanged,
)
from haso_house.ha import OperatorHa, VoiceHa, WitnessHa, facades
from haso_house.ports import (
    DiagnosticsReader,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
    RecorderReader,
    SentenceRecogniser,
    ServiceCaller,
    WitnessFeed,
)
from haso_house.testing import Elm, FakeClock, FakeHaLink, elm_cottage
from tests.ha_facades.voice_rig import last_hour, voice_rig

_ACTUATING_NAMES = frozenset({"CallService", "ServiceCall", "HouseService", "call_service"})


def _public_members(facade: type[object]) -> set[str]:
    return {name for name, _ in inspect.getmembers(facade) if not name.startswith("_")}


def _names_mentioned(facade: type[object]) -> set[str]:
    """Every name the source of one facade CLASS mentions: what it could possibly reach."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(facade)))):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(node.name)
    return names


def _defined_in_the_facades_module() -> set[str]:
    """Every name `facades.py` itself defines: what a class there can reach without an import."""
    names: set[str] = set()
    for node in ast.parse(inspect.getsource(facades)).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_each_facade_is_assignable_to_its_role_ports() -> None:
    rig = voice_rig()
    caller: ServiceCaller = rig.voice
    recogniser: SentenceRecogniser = rig.voice
    recorder: RecorderReader = rig.voice
    diagnostics: DiagnosticsReader = OperatorHa(rig.link)
    feed: WitnessFeed = WitnessHa(rig.link)

    assert all((caller, recogniser, recorder, diagnostics, feed))


def test_each_facade_offers_its_role_and_not_one_method_more() -> None:
    assert _public_members(VoiceHa) == {"call_service", "recognise", "history", "statistics"}
    assert _public_members(OperatorHa) == {"history", "logbook", "system_log"}
    assert _public_members(WitnessHa) == {"watch", "current_state"}


@pytest.mark.parametrize("facade", [OperatorHa, WitnessHa])
def test_the_read_only_facades_never_name_anything_that_actuates(facade: type[object]) -> None:
    mentioned = _names_mentioned(facade)

    assert not mentioned & _ACTUATING_NAMES
    # They share a module with VoiceHa, which legitimately imports what actuates. A read-only
    # facade therefore uses NOTHING that module defines (no helper, no constant, no other
    # class): all it can reach is an import it names itself, which the line above covers.
    assert not mentioned & (_defined_in_the_facades_module() - {facade.__name__})


def test_the_scan_would_notice_the_voice_facade() -> None:
    # The same scans over the one class that MAY actuate, so that a scan which stops seeing
    # anything is itself caught.
    assert _names_mentioned(VoiceHa) >= _ACTUATING_NAMES
    assert _names_mentioned(VoiceHa) & _defined_in_the_facades_module()


def test_the_facades_keep_nothing_at_module_level_that_can_be_rewritten() -> None:
    # The rule ids a refusal is reported under live in a module constant. An importer that
    # could rewrite it could relabel every later alert of the process.
    rewritable = [
        name
        for name, value in vars(facades).items()
        if not name.startswith("__") and isinstance(value, dict | list | set | bytearray)
    ]
    assert rewritable == []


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


def _witness() -> tuple[WitnessHa, FakeHaLink, FakeClock]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    return WitnessHa(link), link, clock


def test_watch_forwards_state_changes_and_nothing_else() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    witness.watch(seen.append)

    link.house.rename(Elm.lounge_lamp, EntityId("light.lounge_reading_lamp"))
    link.disconnect()
    link.reconnect()
    pressed = link.house.press(Elm.kitchen_button)

    assert seen == [pressed], "a registry change and the link going down and up are not evidence"
    assert all(type(event) is StateChanged for event in seen)


def test_the_origin_home_assistant_reported_is_kept() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    witness.watch(seen.append)

    link.house.press(Elm.kitchen_button, origin=EventOrigin.REMOTE)
    link.house.release(Elm.kitchen_button)

    assert [event.origin for event in seen] == [EventOrigin.REMOTE, EventOrigin.LOCAL]
    assert seen[0].old_state is not None
    assert seen[0].new_state is not None
    assert (seen[0].old_state.state, seen[0].new_state.state) == ("off", "on")


def test_unsubscribing_stops_the_feed_and_can_be_repeated() -> None:
    witness, link, _ = _witness()
    seen: list[StateChanged] = []
    others: list[StateChanged] = []
    unsubscribe = witness.watch(seen.append)
    witness.watch(others.append)

    link.house.press(Elm.kitchen_button)
    unsubscribe()
    unsubscribe()
    link.house.release(Elm.kitchen_button)

    assert len(seen) == 1
    assert len(others) == 2, "one watcher leaving does not silence another"


async def test_the_live_state_comes_from_home_assistant_within_three_seconds() -> None:
    witness, link, _ = _witness()
    link.house.press(Elm.kitchen_button)

    state = await witness.current_state(Elm.kitchen_button)
    missing = await witness.current_state(EntityId("binary_sensor.attic_button"))

    assert state is not None
    assert state.state == "on"
    assert missing is None
    assert link.asked == [
        FetchState(Elm.kitchen_button),
        FetchState(EntityId("binary_sensor.attic_button")),
    ]
    assert link.timeouts == [3.0, 3.0]


async def test_a_held_state_read_times_out_on_its_own_budget() -> None:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    witness = WitnessHa(link, read_timeout_s=2.0)
    link.hold(FetchState)
    read = asyncio.ensure_future(witness.current_state(Elm.kitchen_button))

    await clock.advance(1.9)
    assert not read.done()
    await clock.advance(0.1)

    assert read.done()
    with pytest.raises(HaRequestTimeoutError):
        await read
    assert link.timeouts == [2.0]


async def test_a_lost_connection_reaches_the_caller_of_either_facade() -> None:
    witness, link, clock = _witness()
    link.disconnect()

    with pytest.raises(HouseUnavailableError):
        await witness.current_state(Elm.kitchen_button)
    with pytest.raises(HouseUnavailableError):
        await OperatorHa(link).logbook(last_hour(clock, Elm.kitchen_temperature))


async def test_nothing_a_witness_can_do_changes_the_house() -> None:
    witness, link, _ = _witness()
    before = link.house.states()

    witness.watch(lambda _: None)()
    await witness.current_state(Elm.front_door)

    assert link.service_calls == ()
    assert link.house.states() == before
