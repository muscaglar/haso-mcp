"""What is said after a routine ran for a length of time, and what is kept of it.

"Until ..." is counted from the moment it runs, in real minutes, and said in the house's zone.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from haso_house.domain import (
    SPOKEN_OFF,
    AuditKind,
    ConfirmationKind,
    EntryPoint,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    RoutineId,
    RoutineRequest,
    RoutineRun,
    SoftAnswer,
    SpokenConfig,
    SpokenForms,
)
from haso_house.testing import Elm, FakeClock, elm_policy
from haso_house.usecases import ControlService, FastPathService
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final, pending, retry_of, utterance

LONDON = SpokenForms.of(SpokenConfig(), ZoneInfo("Europe/London"))
RUN = ctx(EntryPoint.RUN_ROUTINE)
HEARD = ctx(EntryPoint.HANDLE_UTTERANCE)
KEY = IdempotencyKey("turn-1")


def off_for(minutes: int | None, *, key: IdempotencyKey = KEY) -> RoutineRequest:
    return RoutineRequest(RoutineId("fountain_off"), key, for_minutes=minutes)


def rig_at(start: datetime, spoken: SpokenForms = LONDON) -> Rig:
    """The rig of this folder at `start`, its two services wording times in London's zone."""
    rig, routines = Rig(clock=FakeClock(start)), elm_policy().routines
    rig.control = ControlService(rig.deps, rig.lookup, routines=routines, spoken=spoken)
    rig.fast_path = FastPathService(rig.deps, rig.planner, routines=routines, spoken=spoken)
    return rig


def approves(rig: Rig) -> None:
    rig.approves(Elm.fountain_off, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)


MORNING = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
EVENING = datetime(2026, 3, 2, 21, 3, tzinfo=UTC)
CLOCKS_GO_ON = datetime(2026, 3, 28, 22, 3, tzinfo=UTC)
CLOCKS_GO_BACK = datetime(2026, 10, 24, 22, 3, tzinfo=UTC)  # 23:03 on the house's clock


@pytest.mark.parametrize(
    ("start", "minutes", "until"),
    [
        (MORNING, 15, "quarter past eight in the morning"),
        (MORNING, 723, "three minutes past eight in the evening"),
        (EVENING, 180, "tomorrow at three minutes past midnight"),
        (EVENING, 177, "midnight"),
        (EVENING, 1440, "tomorrow at three minutes past nine in the evening"),
        (CLOCKS_GO_ON, 360, "tomorrow at three minutes past five in the morning"),
        (CLOCKS_GO_BACK, 360, "tomorrow at three minutes past four in the morning"),
    ],
    ids=["today", "tonight", "past midnight", "midnight itself", "a day", "the clocks go on",
         "the clocks go back"],
)  # fmt: skip
async def test_the_reply_says_until_when_on_the_houses_own_clock(
    start: datetime, minutes: int, until: str
) -> None:
    rig = rig_at(start)
    approves(rig)

    envelope = final(await rig.control.run_routine(RUN, off_for(minutes), FIRST))

    assert envelope.say == f"The fountain is off until {until}."
    assert envelope.detail == {
        "routine": "fountain_off",
        "for_minutes": minutes,
        "replayed": False,
    }


async def test_a_sentence_with_a_length_in_it_is_that_very_run() -> None:
    rig = rig_at(MORNING)
    approves(rig)
    sentence = utterance("Can you turn off the fountain for the next six hours, please?")

    envelope = final(await rig.fast_path.handle_utterance(HEARD, sentence, FIRST))

    asked = rig.policy.evaluations[0].proposal
    assert (asked.tool, asked.work) == (
        EntryPoint.RUN_ROUTINE,
        RoutineRun(RoutineId("fountain_off"), 360),
    )
    assert envelope.say == "The fountain is off until two o'clock in the afternoon."
    assert (envelope.detail or {})["for_minutes"] == 360
    assert rig.planner.asked == []


@pytest.mark.parametrize("sentence", [False, True], ids=["run_routine", "a sentence"])
async def test_with_no_length_the_answer_is_what_it_always_was(sentence: bool) -> None:
    rig = rig_at(MORNING)
    approves(rig)
    call: Callable[[], Awaitable[object]] = (
        (lambda: rig.fast_path.handle_utterance(HEARD, utterance("Turn off the fountain"), FIRST))
        if sentence
        else (lambda: rig.control.run_routine(RUN, off_for(None), FIRST))
    )

    envelope = final(await call())  # type: ignore[arg-type]

    assert envelope.say == "The fountain is off until the morning."
    assert envelope.detail == {"routine": "fountain_off", "replayed": False}
    assert [record.for_minutes for record in rig.records(AuditKind.DECISION)] == [None]


@pytest.mark.parametrize(
    ("wait_s", "until"),
    [(0, "nine o'clock in the morning"), (30, "one minute past nine in the morning")],
)
async def test_until_is_counted_from_the_yes_and_not_from_the_question(
    wait_s: float, until: str
) -> None:
    rig = rig_at(MORNING + timedelta(seconds=30))
    rig.asks(ConfirmationKind.SOFT, Elm.fountain_off)
    approves(rig)

    question = pending(await rig.control.run_routine(RUN, off_for(60), FIRST))
    await rig.clock.advance(wait_s)
    yes = retry_of(question.challenge, SoftAnswer.ACCEPTED)
    done = final(await rig.control.run_routine(RUN, off_for(60), yes))

    assert done.say == f"The fountain is off until {until}."


async def test_the_same_call_sent_again_runs_nothing_and_says_the_first_reply() -> None:
    rig = rig_at(MORNING)
    approves(rig)

    first = final(await rig.control.run_routine(RUN, off_for(60), FIRST))
    await rig.clock.advance(59)
    again = final(await rig.control.run_routine(RUN, off_for(60), FIRST))

    assert again.say == first.say
    assert (again.detail or {})["replayed"] is True
    assert len(rig.runner.executed) == 1


async def test_where_no_end_can_be_said_nothing_false_is_said() -> None:
    rig = rig_at(MORNING, SPOKEN_OFF)
    approves(rig)

    envelope = final(await rig.control.run_routine(RUN, off_for(60), FIRST))

    assert envelope.say is None
    assert (envelope.detail or {})["for_minutes"] == 60


async def test_the_decision_on_the_trail_says_how_long_was_asked_for_whatever_came_of_it() -> None:
    rig = rig_at(MORNING)
    rig.refuses(ReasonCode.LENGTH_NOT_ALLOWED)

    await rig.control.run_routine(RUN, off_for(5), FIRST)

    (decided,) = rig.records(AuditKind.DECISION)
    assert (decided.reason, decided.for_minutes) == (ReasonCode.LENGTH_NOT_ALLOWED, 5)
