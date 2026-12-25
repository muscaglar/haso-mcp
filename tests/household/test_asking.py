"""The questions before a household write, and when nobody can be asked."""

from __future__ import annotations

import asyncio
from dataclasses import fields, replace

import pytest

from haso_house.domain import (
    CallContext,
    ChallengeId,
    ClientConfirm,
    ClientId,
    ConfirmationRound,
    EntryPoint,
    PendingConfirmation,
    PhoneMessageRequest,
    ReasonCode,
    SayInRoomRequest,
    SoftAnswer,
    TodoItemRequest,
    ToolEnvelope,
    ToolOutcome,
    args_digest,
    say_for,
)
from haso_house.household import AskFirst, HouseholdDesk, NotesService
from haso_house.household.asking import (
    Write,
    note_question,
    phone_question,
    speech_question,
    todo_question,
)
from haso_house.household.testing import InMemoryNotes
from haso_house.testing import (
    FakeChallengeLedger,
    FakeClock,
    FakeConfirmedWords,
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
    (todo_question(False, ["milk"], "shopping"), "Shall I add milk to the shopping list?"),
    (todo_question(True, ["milk"], "shopping"), "Shall I tick off milk on the shopping list?"),
    (todo_question(False, ["milk"], "wish list"), "Shall I add milk to the wish list?"),
    (todo_question(False, [LONG], "jobs"), "Shall I add that to the jobs list?"),
    (todo_question(False, ["tea", "jam"], "jobs"), "Shall I add tea and jam to the jobs list?"),
    (todo_question(True, ["tea", LONG], "jobs"), "Shall I tick off 2 things on the jobs list?"),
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
    (
        phone_question("Dinner", "Ana", None, "Ben is late"),
        "Shall I send the note Dinner, titled Ben is late, to Ana's phone?",
    ),
    (
        phone_question(LONG, "Ana", "Old Mill", LONG),
        "Shall I send that note, with a title of its own, to Ana's phone, "
        "with directions to Old Mill?",
    ),
    (speech_question("dinner is ready", "Snug"), "Shall I say dinner is ready in the Snug?"),
    (speech_question(LONG, "Snug"), "Shall I say that in the Snug?"),
]


@pytest.mark.parametrize(("asked", "expected"), QUESTIONS)
def test_a_question_says_what_was_dictated_when_it_is_a_phrase_and_else_that(
    asked: str, expected: str
) -> None:
    assert asked == expected


@pytest.mark.parametrize(
    ("dictated", "said"),
    [
        # A number keeps the marks that make it that number.
        ("1.5 kg flour", "1.5 kg flour"),
        ("1,5 kg flour", "1,5 kg flour"),
        ("2% milk", "2% milk"),
        ("milk (2%)", "milk 2%"),
        ("Take 2.5 ml at 8", "Take 2.5 ml at 8"),
        ("dentist at 8:30.", "dentist at 8:30"),
        ("1/2 a cabbage", "1/2 a cabbage"),
        ("give Ana £12.50", "give Ana £12.50"),
        ("batteries, 2-3 packs", "batteries, 2-3 packs"),
        # What only closes or wraps words is no loss, and a list keeps its commas.
        ("fish, chips, peas!", "fish, chips, peas"),
        ("\u201cBlue Moon\u201d candles", "Blue Moon candles"),
        ("Dad\u2019s tablets", "Dad's tablets"),
        ("call Dr. Moon", "call Dr Moon"),
        # Anything else would be missing from what is said, so the question says "that".
        ("bake at 180 °C", "that"),
        ("take .5 ml", "that"),
        ("take 2. 5 ml", "that"),
        ("1½ onions", "that"),
        ("size > 40 screws", "that"),
        ("+3 eggs", "that"),
        ("mail ana@home.example", "that"),
        ("salt/pepper", "that"),
        ("room #4 key", "that"),
        ("eggs\u200b x12", "that"),
        ("milk\neggs", "that"),
        ("12:30", "that"),  # no word in it: a phrase holds one
    ],
)
def test_what_was_dictated_is_said_whole_or_not_at_all(dictated: str, said: str) -> None:
    assert (
        todo_question(False, [dictated], "shopping") == f"Shall I add {said} to the shopping list?"
    )
    assert speech_question(dictated, "Snug") == f"Shall I say {said} in the Snug?"
    if said != "that":
        assert note_question(dictated) == f"Shall I note down {said}?"
        assert phone_question(dictated, "Ana", dictated) == (
            f"Shall I send the note {said} to Ana's phone, with directions to {said}?"
        )
    else:
        assert note_question(dictated) == "Shall I note that down?"
        assert phone_question(dictated, "Ana", dictated) == (
            "Shall I send that note to Ana's phone, with directions?"
        )


def test_what_was_dictated_ends_no_question_before_its_end() -> None:
    questions = [
        note_question(TRAP),
        todo_question(False, ["tea", TRAP], "shopping"),
        todo_question(False, [TRAP], "shopping"),
        phone_question(TRAP, "Ana", TRAP, TRAP),
        speech_question(TRAP, "Snug"),
    ]

    for question in questions:
        assert "." not in question
        assert question.startswith("Shall I ")
        assert question.count("?") == 1 and question.endswith("?")


def test_a_yes_is_to_everything_the_write_does() -> None:
    """A yes writes ALL the arguments. One this list does not know is one no question says.

    When this fails, say the new argument in the question of its write (several items: every one,
    or how many), and then add it here.
    """
    said = {
        TodoItemRequest: {"item", "also", "list_name"},
        SayInRoomRequest: {"room", "text"},
        # `mode` is not said: it changes how to travel, and not for whom the note is, what it says
        # or where it leads.
        PhoneMessageRequest: {"person", "text", "destination", "title"} | {"mode"},
    }

    assert {asked: {field.name for field in fields(asked)} for asked in said} == said


async def _no_question() -> str:
    raise AssertionError("it was asked already")


class Rig:
    def __init__(self, *, can_ask: bool = True) -> None:
        clock, telemetry = FakeClock(), RecordingTelemetry()
        self.clock = clock
        self.guard, self.notes, self.limiter = RecordingCallGuard(), InMemoryNotes(), OpenLimiter()
        self.audit = InMemoryAuditSink()
        ledger = FakeChallengeLedger(clock, SequentialIdSource())
        asking = AskFirst(
            self.guard,
            ledger,
            self.limiter,
            self.audit,
            FakeConfirmedWords(clock),
            clock,
            telemetry,
        )
        self.desk = HouseholdDesk(
            self.guard,
            RecordingTaintLedger(),
            clock,
            telemetry,
            asking=asking if can_ask else None,
        )
        self.tools = NotesService(self.desk, self.notes)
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


NOT_CONFIRMED = say_for(ReasonCode.CHALLENGE_UNKNOWN)


async def _confirmed(rig: Rig) -> ConfirmationRound:
    asked = await rig.note(ConfirmationRound())
    assert isinstance(asked, PendingConfirmation)
    return _yes_to(asked.challenge.challenge_id)


def _told(answer: ToolOutcome) -> str | None:
    assert isinstance(answer, ToolEnvelope)
    assert answer.reason is ReasonCode.CHALLENGE_UNKNOWN
    return answer.say


async def test_a_yes_sent_again_hears_what_became_of_the_write_for_a_minute() -> None:
    rig = Rig()
    yes = await _confirmed(rig)
    rig.notes.broken = True
    failed = await rig.note(yes)
    assert isinstance(failed, ToolEnvelope)
    assert failed.reason is ReasonCode.HISTORY_UNAVAILABLE

    assert _told(await rig.note(yes)) == failed.say, "that it could not be saved, too"
    await rig.clock.advance(61.0)
    assert _told(await rig.note(yes)) == NOT_CONFIRMED


async def test_a_yes_sent_again_while_the_write_runs_is_told_so_and_writes_nothing() -> None:
    rig = Rig()
    yes = await _confirmed(rig)
    at_it, go_on = asyncio.Event(), asyncio.Event()

    async def slow() -> ToolEnvelope:
        at_it.set()
        await go_on.wait()
        return ToolEnvelope.ok(say="Noted.")

    write = Write(EntryPoint.NOTES_APPEND, {"text": "feed the cat"}, _no_question)
    ctx = call_context(rig.client, EntryPoint.NOTES_APPEND)
    first = asyncio.create_task(rig.desk.write(ctx, write, slow, yes))
    await at_it.wait()

    assert _told(await rig.note(yes)) == "I'm still working on that."
    first.cancel()  # the client hung up: whether it was written, nobody knows
    with pytest.raises(asyncio.CancelledError):
        await first
    assert _told(await rig.note(yes)) == say_for(ReasonCode.EXECUTION_FAILED)
    assert rig.notes.appended == []


async def test_what_became_of_a_write_is_told_to_its_own_client_and_call_only() -> None:
    rig = Rig()
    yes = await _confirmed(rig)
    await rig.note(yes)

    async def other_words(ctx: CallContext) -> ToolOutcome:
        return await rig.tools.notes_append(ctx, "sell the cat", yes)

    assert _told(await other_words(call_context(rig.client, EntryPoint.FIND))) == NOT_CONFIRMED
    rig.client = replace(rig.client, client_id=ClientId("another-node"))
    assert _told(await rig.note(yes)) == NOT_CONFIRMED
    assert rig.notes.appended == ["feed the cat"]
