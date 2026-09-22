"""From a finger on the button to the proof a use case is handed: the real parts, together.

The watcher is given the real `ChallengeBook` as its `EvidenceInbox`, the real
`EntityEdgeWitness` as its one source, and the in-memory Elm Cottage as Home Assistant.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain import (
    ChallengeId,
    ConfirmationKind,
    DebouncedPress,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
)
from haso_house.ports import (
    ChallengeMismatchError,
    EvidenceVerdict,
    LogEvent,
    MetricName,
    SpanName,
    WaitOutcome,
)
from haso_house.testing import KITCHEN_BUTTON, Elm, SequentialIdSource
from tests.challenges_witness.rig import (
    DIGEST,
    KITCHEN,
    LOUNGE,
    PROMPT,
    Kitchen,
    Watch,
    answer_at_once,
    binding,
    finished,
    kitchen,
    running,
    watch_over,
)

BUTTON = Elm.kitchen_button
WITNESS = ConfirmationKind.WITNESS


@dataclass(frozen=True, slots=True)
class Cottage:
    """The confirmation path of Elm Cottage, wired as the composition root wires it."""

    room: Kitchen
    book: ChallengeBook
    watch: Watch

    def verdicts(self, verdict: EvidenceVerdict) -> float:
        return self.room.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=verdict)


def cottage() -> Cottage:
    room = kitchen()
    book = ChallengeBook(room.clock, SequentialIdSource("challenge"), room.telemetry)
    return Cottage(room, book, watch_over(room, book))


async def _press_and_let_go(room: Kitchen) -> None:
    """Hold the button long enough for the watcher to ask Home Assistant, then release it."""
    room.house.press(BUTTON)
    await room.clock.settle()
    room.house.release(BUTTON)
    await room.clock.settle()


async def test_a_press_after_the_request_becomes_the_proof_the_book_hands_out() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        challenge = book.issue(binding(WITNESS), PROMPT)
        await room.clock.advance(2)
        room.house.press(BUTTON)
        pressed_at = room.clock.now()
        await room.clock.settle()

        assert await answer_at_once(book, room.clock, challenge.challenge_id) is True
        book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
        confirmed = book.consume(challenge.challenge_id)

    assert confirmed.proof == Evidence(
        EvidenceKind.ENTITY_EDGE, KITCHEN, KITCHEN_BUTTON, BUTTON, pressed_at, EventOrigin.LOCAL
    )
    assert home.verdicts(EvidenceVerdict.ACCEPTED) == 1
    (accepted,) = room.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_ACCEPTED)
    # Whose press (its task has no request), and which challenge it closed (only the book knows).
    assert dict(accepted.context) == {"client_id": KITCHEN, "challenge_id": challenge.challenge_id}


async def test_a_press_in_the_middle_of_a_long_poll_ends_it() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        challenge = book.issue(binding(WITNESS), PROMPT)
        waiting = asyncio.ensure_future(book.wait_for_evidence(challenge.challenge_id, 10.0))
        await room.clock.advance(4)
        assert not waiting.done()

        room.house.press(BUTTON)
        await room.clock.settle()

        assert await finished(waiting) is True


async def test_a_press_before_the_request_proves_nothing() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()
        challenge = book.issue(binding(WITNESS), PROMPT)

        assert await answer_at_once(book, room.clock, challenge.challenge_id, 0.0) is False
        with pytest.raises(ChallengeMismatchError):
            book.consume(challenge.challenge_id)

    assert home.verdicts(EvidenceVerdict.NO_PENDING_CHALLENGE) == 1


async def test_a_forged_remote_press_confirms_nothing() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        challenge = book.issue(binding(WITNESS), PROMPT)
        await room.clock.advance(2)
        room.house.press(BUTTON, origin=EventOrigin.REMOTE)
        await room.clock.settle()

        with pytest.raises(ChallengeMismatchError):
            book.consume(challenge.challenge_id)

    assert home.verdicts(EvidenceVerdict.NOT_LOCAL) == 1
    assert home.verdicts(EvidenceVerdict.ACCEPTED) == 0


async def test_the_kitchen_button_confirms_nothing_for_the_lounge_node() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        theirs = book.issue(binding(WITNESS, LOUNGE), PROMPT)
        await room.clock.advance(2)
        room.house.press(BUTTON)
        await room.clock.settle()

        with pytest.raises(ChallengeMismatchError):
            book.consume(theirs.challenge_id)

    assert home.verdicts(EvidenceVerdict.NO_PENDING_CHALLENGE) == 1


async def test_every_press_gets_exactly_one_verdict() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        await _press_and_let_go(room)
        book.issue(binding(WITNESS), PROMPT)
        await room.clock.advance(1)
        await _press_and_let_go(room)
        await room.let_the_button_settle()
        await _press_and_let_go(room)

    assert home.verdicts(EvidenceVerdict.NO_PENDING_CHALLENGE) == 1
    assert home.verdicts(EvidenceVerdict.DEBOUNCED) == 1
    assert home.verdicts(EvidenceVerdict.ACCEPTED) == 1
    assert room.telemetry.total(MetricName.WITNESS_EVIDENCE) == 3


# ------------------------------------------------------------------------------------------------
# A press that came too soon: it proves nothing, keeps the challenge as it was, and is said once.
# ------------------------------------------------------------------------------------------------


async def _bounce(room: Kitchen) -> None:
    """Let go and press again 200 ms later: a genuine edge that only the debounce rejects."""
    room.house.release(BUTTON)
    await room.clock.advance(0.2)
    room.house.press(BUTTON)
    await room.clock.settle()


async def test_a_press_that_came_too_soon_ends_the_held_round_and_is_owed_words_once() -> None:
    home = cottage()
    room, book = home.room, home.book

    async with running(home.watch):
        await room.let_the_button_settle()
        room.house.press(BUTTON)  # pressed for something else, before this request
        await room.clock.settle()
        challenge = book.issue(binding(WITNESS), PROMPT)
        waiting = asyncio.ensure_future(book.wait_for_evidence(challenge.challenge_id, 10.0))
        await room.clock.advance(1)
        await _bounce(room)

        assert await finished(waiting) is False, "woken at once, and NOT confirmed"
        assert book.take_press_again(challenge.challenge_id) is True
        assert book.take_press_again(challenge.challenge_id) is False, "asking settles it"
        with pytest.raises(ChallengeMismatchError):  # it holds no evidence: nothing was proved
            book.consume(challenge.challenge_id)

        # The challenge is as it was, and the next round WAITS again instead of spinning.
        again = asyncio.ensure_future(book.wait_for_evidence(challenge.challenge_id, 10.0))
        await room.clock.advance(4)
        assert not again.done()
        await _bounce(room)  # a second one in the life of the same challenge
        await room.clock.advance(6)
        assert await finished(again) is False
        assert book.take_press_again(challenge.challenge_id) is False, "said once"

    assert home.verdicts(EvidenceVerdict.DEBOUNCED) == 2, "each press still gets its one verdict"
    assert home.verdicts(EvidenceVerdict.ACCEPTED) == 0
    waits = room.telemetry.spans_named(SpanName.CHALLENGE_WAIT)
    assert [span.attributes["outcome"] for span in waits] == [
        WaitOutcome.PRESS_AGAIN,  # not a "timeout" of one second
        WaitOutcome.TIMEOUT,
    ]


async def test_a_press_that_came_too_soon_between_two_rounds_is_told_by_the_next_one() -> None:
    home = cottage()
    room, book = home.room, home.book
    challenge = book.issue(binding(WITNESS), PROMPT)
    await room.clock.advance(1)

    book.debounced(DebouncedPress(KITCHEN, room.clock.now()))

    assert await answer_at_once(book, room.clock, challenge.challenge_id) is False
    assert book.take_press_again(challenge.challenge_id) is True


@pytest.mark.parametrize("why", ["nobody waits", "another client", "before the mint", "proved"])
async def test_a_press_that_came_too_soon_is_owed_no_words_unless_it_alone_stood_in_the_way(
    why: str,
) -> None:
    home = cottage()
    room, book = home.room, home.book
    early = room.clock.now()
    await room.clock.advance(1)
    owner = LOUNGE if why == "another client" else KITCHEN
    challenge = None if why == "nobody waits" else book.issue(binding(WITNESS, owner), PROMPT)
    await room.clock.advance(1)
    if why == "proved":  # a press already counted: the round is about to end in a yes
        counted = Evidence(
            EvidenceKind.ENTITY_EDGE,
            KITCHEN,
            KITCHEN_BUTTON,
            BUTTON,
            room.clock.now(),
            EventOrigin.LOCAL,
        )
        assert book.offer(counted)

    book.debounced(DebouncedPress(KITCHEN, early if why == "before the mint" else room.clock.now()))

    asked_of = ChallengeId("nobody-waits") if challenge is None else challenge.challenge_id
    assert book.take_press_again(asked_of) is False
