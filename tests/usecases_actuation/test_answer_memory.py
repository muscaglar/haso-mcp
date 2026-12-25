"""The answer memory by itself, and where the actuation path looks at it: after admission."""

from __future__ import annotations

import asyncio

from haso_house.domain import (
    ActuationRef,
    ArgsDigest,
    CallStatus,
    ClientId,
    DecisionId,
    EntityOutcome,
    ExecutionReport,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    RequestId,
    ToolEnvelope,
)
from haso_house.ports import LogEvent, MetricName
from haso_house.testing import Elm, FakeClock, RecordingTelemetry
from haso_house.usecases import AnswerMemory
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final, turn_on

KITCHEN, LOUNGE = ClientId("kitchen-node"), ClientId("lounge-node")
DONE = ToolEnvelope.ok(say="Good night.", detail={"changed": ["light.a"], "replayed": False})


def _ref(key: str = "turn-1", digest: str = "digest-1") -> ActuationRef:
    return ActuationRef(RequestId("r-1"), IdempotencyKey(key), ArgsDigest(digest))


def _report(clock: FakeClock, *, ran: bool = True, replayed: bool = False) -> ExecutionReport:
    status = CallStatus.EXECUTED if ran else CallStatus.FAILED
    outcome = EntityOutcome(Elm.kitchen_ceiling, HouseService.LIGHT_TURN_ON, status)
    return ExecutionReport(DecisionId("d-1"), (outcome,), clock.now(), clock.now(), replayed)


def _memory(capacity: int = 3) -> tuple[AnswerMemory, FakeClock, RecordingTelemetry]:
    clock, telemetry = FakeClock(), RecordingTelemetry()
    return AnswerMemory(clock, telemetry, capacity=capacity), clock, telemetry


def test_the_first_answer_comes_back_whole_and_marked_and_is_counted_as_a_replay() -> None:
    memory, clock, telemetry = _memory()
    assert memory.keep(KITCHEN, _ref(), _report(clock), DONE, clock.monotonic()) is DONE

    again = memory.recall(KITCHEN, _ref(), dry_run=False)

    assert again is not None
    assert (again.status, again.say) == (DONE.status, "Good night.")
    assert again.detail == {"changed": ["light.a"], "replayed": True}
    assert DONE.detail == {"changed": ["light.a"], "replayed": False}, "the stored one is untouched"
    assert telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 1


def test_what_did_not_execute_and_what_is_itself_a_replay_is_never_kept() -> None:
    memory, clock, _ = _memory()
    nothing_ran = ToolEnvelope.because(ReasonCode.EXECUTION_FAILED)

    memory.keep(KITCHEN, _ref("a"), _report(clock, ran=False), nothing_ran, clock.monotonic())
    memory.keep(KITCHEN, _ref("b"), _report(clock, replayed=True), DONE, clock.monotonic())

    assert memory.recall(KITCHEN, _ref("a"), dry_run=False) is None
    assert memory.recall(KITCHEN, _ref("b"), dry_run=False) is None, "its window must not move"


async def test_a_dry_run_another_client_and_the_end_of_the_window_all_find_nothing() -> None:
    memory, clock, _ = _memory()
    dispatched = clock.monotonic()
    memory.keep(KITCHEN, _ref(), _report(clock), DONE, dispatched)

    assert memory.recall(KITCHEN, _ref(), dry_run=True) is None
    assert memory.recall(LOUNGE, _ref(), dry_run=False) is None
    await clock.advance(59.9)
    assert memory.recall(KITCHEN, _ref(), dry_run=False) is not None
    await clock.advance(0.1)  # sixty seconds from the DISPATCH, the executor's own window
    assert memory.recall(KITCHEN, _ref(), dry_run=False) is None


def test_the_same_key_with_other_arguments_is_a_conflict_that_is_logged() -> None:
    memory, clock, telemetry = _memory()
    memory.keep(KITCHEN, _ref(), _report(clock), DONE, clock.monotonic())

    mixed_up = memory.recall(KITCHEN, _ref(digest="digest-2"), dry_run=False)

    assert mixed_up is not None and mixed_up.reason is ReasonCode.IDEMPOTENCY_CONFLICT
    assert len(telemetry.events_named(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT)) == 1
    assert telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0


def test_the_memory_is_bounded_and_the_answer_not_asked_for_the_longest_goes_first() -> None:
    memory, clock, _ = _memory(capacity=3)
    for key in ("a", "b", "c"):
        memory.keep(KITCHEN, _ref(key), _report(clock), DONE, clock.monotonic())
    assert memory.recall(KITCHEN, _ref("a"), dry_run=False) is not None  # "a" was just asked for

    memory.keep(KITCHEN, _ref("d"), _report(clock), DONE, clock.monotonic())

    held = {key: memory.recall(KITCHEN, _ref(key), dry_run=False) is not None for key in "abcd"}
    assert held == {"a": True, "b": False, "c": True, "d": True}


async def test_answers_whose_window_is_over_do_not_take_the_place_of_live_ones() -> None:
    memory, clock, _ = _memory(capacity=2)
    memory.keep(KITCHEN, _ref("old"), _report(clock), DONE, clock.monotonic())
    await clock.advance(61.0)
    for key in ("b", "c"):
        memory.keep(KITCHEN, _ref(key), _report(clock), DONE, clock.monotonic())

    held = {key: memory.recall(KITCHEN, _ref(key), dry_run=False) is not None for key in ("b", "c")}
    assert held == {"b": True, "c": True}, "the expired one was dropped, not a live one"


async def test_a_run_longer_than_the_window_is_answered_to_whoever_waits_for_it() -> None:
    memory, clock, _ = _memory()
    dispatched = clock.monotonic()
    memory.begin(KITCHEN, _ref())
    waiting = asyncio.ensure_future(memory.given(KITCHEN, _ref(), dry_run=False))
    await clock.advance(64.0)
    assert not waiting.done()

    memory.keep(KITCHEN, _ref(), _report(clock), DONE, dispatched)
    memory.over(KITCHEN, _ref())
    answer = await asyncio.wait_for(waiting, 1.0)

    assert answer is not None and answer.detail == {"changed": ["light.a"], "replayed": True}
    assert memory.recall(KITCHEN, _ref(), dry_run=False) is None, "sixty seconds from the dispatch"
    assert memory.told(KITCHEN, _ref()) == "Good night.", "sixty seconds from its end"
    await clock.advance(60.0)
    assert memory.told(KITCHEN, _ref()) is None


async def test_only_the_call_that_began_ends_and_only_once_it_ended_as_often() -> None:
    memory, clock, _ = _memory()
    memory.begin(KITCHEN, _ref())  # its yes was used up
    memory.begin(KITCHEN, _ref())  # its run began
    memory.begin(KITCHEN, _ref(digest="digest-2"))  # the key again, for something else
    waiting = asyncio.ensure_future(memory.given(KITCHEN, _ref(), dry_run=False))

    memory.over(KITCHEN, _ref(digest="digest-2"))
    memory.over(KITCHEN, _ref())

    assert memory.told(KITCHEN, _ref()) == "I'm still working on that."
    assert memory.told(KITCHEN, _ref(digest="digest-2")) is None
    await clock.settle()
    assert not waiting.done()
    memory.over(KITCHEN, _ref())
    assert await asyncio.wait_for(waiting, 1.0) is None, "nothing of it ran: evaluate it as usual"
    assert memory.told(KITCHEN, _ref()) is None


async def test_a_call_started_over_hears_that_its_own_run_failed_and_starts_no_other() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    rig.runner.failing.add(Elm.kitchen_ceiling)
    rig.runner.gate = asyncio.Event()
    first = asyncio.ensure_future(rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))
    await rig.clock.settle()
    over = asyncio.ensure_future(rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))
    await rig.clock.settle()

    rig.runner.gate.set()
    failed, again = final(await first), final(await over)

    assert failed.reason is again.reason is ReasonCode.EXECUTION_FAILED
    assert again.detail == {"replayed": True}
    assert len(rig.runner.executed) == 1


async def test_the_path_asks_the_memory_after_admission_and_before_anything_else() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    first = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))
    del rig.journal[:]

    again = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert first.detail is not None and again.detail == {**first.detail, "replayed": True}
    # Admitted, charged and its claims observed as any call; then answered. No snapshot, no
    # resolving, no policy, no decision record, no mint, no run.
    assert rig.journal == ["admit", "observe", "conclude"]
    assert rig.guard.admitted[-1][1] is True, "a replay is charged to the rate limit"
    assert len(rig.runner.executed) == 1


async def test_a_call_refused_at_admission_never_reaches_the_memory() -> None:
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.CLIENT_SUSPENDED)  # or `rate_limited`
    del rig.journal[:]

    refused = final(await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST))

    assert refused.reason is ReasonCode.CLIENT_SUSPENDED
    assert rig.journal == ["admit", "conclude"]
    assert rig.telemetry.total(MetricName.IDEMPOTENT_REPLAYS) == 0, "the memory was not asked"
