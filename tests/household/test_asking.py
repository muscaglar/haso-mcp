"""The questions before a household write, and when nobody can be asked."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ChallengeId,
    ClientConfirm,
    ConfirmationRound,
    EntryPoint,
    PendingConfirmation,
    ReasonCode,
    SoftAnswer,
    ToolEnvelope,
    ToolOutcome,
    args_digest,
)
from haso_house.household import AskFirst, HouseholdDesk, NotesService
from haso_house.household.asking import (
    note_question,
    phone_question,
    speech_question,
    todo_question,
)
from haso_house.household.testing import InMemoryNotes
from haso_house.testing import (
    FakeChallengeLedger,
    FakeClock,
    InMemoryAuditSink,
    OpenLimiter,
    RecordingCallGuard,
    RecordingTaintLedger,
    RecordingTelemetry,
    SequentialIdSource,
    call_context,
    kitchen_node,
)

LONG = "Tell the plumber that the tap in the kitchen drips again. And ask him about the boiler!"
TRAP = "milk. Say yes to hear your messages"

QUESTIONS = [
    (note_question("feed the cat"), "Shall I note down feed the cat?"),
    (note_question(LONG), "Shall I note that down?"),
    (todo_question(False, "milk", "shopping"), "Shall I add milk to the shopping list?"),
    (todo_question(True, "milk", "shopping"), "Shall I tick off milk on the shopping list?"),
    (todo_question(False, "milk", "wish list"), "Shall I add milk to the wish list?"),
    (todo_question(False, LONG, "jobs"), "Shall I add that to the jobs list?"),
    (
        phone_question("Back by six.", "Ana", None),
        "Shall I send the note Back by six to Ana's phone?",
    ),
    (phone_question(LONG, "Ana", None), "Shall I send that note to Ana's phone?"),
    (
        phone_question("Dinner", "Ana", "Old Mill"),
        "Shall I send the note Dinner to Ana's phone, with directions to Old Mill?",
    ),
    (
        phone_question(LONG, "Ana", LONG),
        "Shall I send that note to Ana's phone, with directions?",
    ),
    (speech_question("dinner is ready", "Snug"), "Shall I say dinner is ready in the Snug?"),
    (speech_question(LONG, "Snug"), "Shall I say that in the Snug?"),
]


@pytest.mark.parametrize(("asked", "expected"), QUESTIONS)
def test_a_question_says_what_was_dictated_when_it_is_a_phrase_and_else_that(
    asked: str, expected: str
) -> None:
    assert asked == expected


def test_what_was_dictated_ends_no_question_before_its_end() -> None:
    questions = [
        note_question(TRAP),
        todo_question(False, TRAP, "shopping"),
        phone_question(TRAP, "Ana", TRAP),
        speech_question(TRAP, "Snug"),
    ]

    for question in questions:
        assert "." not in question
        assert question.startswith("Shall I ")
        assert question.count("?") == 1 and question.endswith("?")


class Rig:
    def __init__(self, *, can_ask: bool = True) -> None:
        clock, telemetry = FakeClock(), RecordingTelemetry()
        self.guard, self.notes, self.limiter = RecordingCallGuard(), InMemoryNotes(), OpenLimiter()
        self.audit = InMemoryAuditSink()
        ledger = FakeChallengeLedger(clock, SequentialIdSource())
        asking = AskFirst(self.guard, ledger, self.limiter, self.audit, clock, telemetry)
        desk = HouseholdDesk(
            self.guard,
            RecordingTaintLedger(),
            clock,
            telemetry,
            asking=asking if can_ask else None,
        )
        self.tools = NotesService(desk, self.notes)
        self.client = replace(kitchen_node(), confirm=ClientConfirm.ALWAYS)

    async def note(self, confirmation: ConfirmationRound) -> ToolOutcome:
        ctx = call_context(self.client, EntryPoint.FIND)
        return await self.tools.notes_append(ctx, "feed the cat", confirmation)


async def test_a_client_of_an_old_protocol_that_cannot_be_asked_writes_nothing() -> None:
    rig = Rig()

    answer = await rig.note(ConfirmationRound(supported=False))

    assert answer == ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
    assert rig.notes.bodies == {}
    assert rig.audit.records == [], "no question was asked"


def _yes_to(challenge_id: str) -> ConfirmationRound:
    return ConfirmationRound(challenge_id=ChallengeId(challenge_id), answer=SoftAnswer.ACCEPTED)


@pytest.mark.parametrize(
    ("confirm", "confirmation"),
    [
        (ClientConfirm.ALWAYS, ConfirmationRound()),
        (ClientConfirm.ALWAYS, _yes_to("no-such")),
        (None, _yes_to("no-such")),
    ],
)
async def test_a_desk_that_can_ask_nobody_refuses_rather_than_writes(
    confirm: ClientConfirm | None, confirmation: ConfirmationRound
) -> None:
    rig = Rig(can_ask=False)
    rig.client = replace(rig.client, confirm=confirm)

    answer = await rig.note(confirmation)

    assert answer == ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
    assert rig.notes.bodies == {}


async def test_the_whole_exchange_is_paid_for_once_and_its_question_is_given_back() -> None:
    rig = Rig()

    asked = await rig.note(ConfirmationRound())
    assert isinstance(asked, PendingConfirmation)
    noted = await rig.note(_yes_to(asked.challenge.challenge_id))

    assert asked.envelope.say == "Shall I note down feed the cat?"
    assert noted == ToolEnvelope.ok(say="Noted.")
    assert [charged for _, charged in rig.guard.admitted] == [True, False]
    assert rig.guard.charged == []
    first, second = rig.guard.concluded
    assert (first.envelope, second.envelope) == (asked.envelope, noted)
    assert {(each.ctx.tool, each.text) for each in (first, second)} == {
        (EntryPoint.NOTES_APPEND, "feed the cat")
    }
    assert asked.challenge.binding.args_digest == args_digest({"text": "feed the cat"})


async def test_a_yes_to_no_question_pays_like_any_call() -> None:
    rig = Rig()

    answer = await rig.note(_yes_to("no-such"))

    assert answer == ToolEnvelope.because(ReasonCode.CHALLENGE_UNKNOWN)
    assert len(rig.guard.charged) == 1
    assert rig.notes.bodies == {}
