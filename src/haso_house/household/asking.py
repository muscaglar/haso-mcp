"""A household write of a client that is asked first (`confirm: always`): the question and its yes.

The same SOFT round as an action's (docs/CONTRACTS.md section 5): single use, bound to the client,
the tool and the arguments, and one open question per client whichever mount asked it. The same yes
sent again, because its answer was lost, writes nothing and hears what became of the first. Every
other client writes as it did, and is never asked here.

The questions are below. What was dictated is said back when it is a phrase (`_dictated`), since
mishearing it is what the question is for; any other text gives way to "that". The names of lists,
rooms and people are the owner's own words from household.yaml.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from haso_house.domain import (
    ActuationRef,
    AuditEvent,
    AuditKind,
    AuditRecord,
    CallContext,
    ChallengeBinding,
    ChallengeId,
    ConfirmationKind,
    ConfirmationRound,
    EntryPoint,
    IdempotencyKey,
    JsonObject,
    PendingConfirmation,
    PolicyHash,
    ReasonCode,
    SoftAnswer,
    ToolEnvelope,
    ToolOutcome,
    args_digest,
    spoken_name,
)
from haso_house.ports import (
    AuditSink,
    CallGuard,
    ChallengeBusyError,
    ChallengeError,
    ChallengeLedger,
    Clock,
    ConfirmedWords,
    RateLimiter,
    Telemetry,
    record_within,
)

FIRST_ROUND = ConfirmationRound()
"""A call that answers no question yet."""

_NO_POLICY = PolicyHash("")
"""No policy decides a household write: the arguments say all of what a yes is to."""

_MOST_ASKED_ABOUT = 100
"""Characters: a question that names more items than this holds is too long to listen to."""


@dataclass(frozen=True, slots=True)
class Write:
    """One write as somebody can be asked about it."""

    tool: EntryPoint
    arguments: JsonObject
    question: Callable[[], Awaitable[str | ToolEnvelope]]
    """The question, or the refusal of a write that could not be done anyhow. Looked up only when
    somebody is to be asked; it changes nothing."""


@dataclass(frozen=True, slots=True)
class AskFirst:
    """Asks before a write, for a client whose own `confirm` says so."""

    guard: CallGuard
    challenges: ChallengeLedger
    limiter: RateLimiter
    audit: AuditSink
    answers: ConfirmedWords
    clock: Clock
    telemetry: Telemetry

    async def settle(
        self,
        ctx: CallContext,
        write: Write,
        work: Callable[[], Awaitable[ToolEnvelope]],
        confirmation: ConfirmationRound,
    ) -> ToolOutcome:
        """The answer to the call. `work` is run at once, after a yes, or not at all."""
        challenge_id = confirmation.challenge_id
        if challenge_id is not None:
            with self.telemetry.bound(challenge_id=challenge_id):
                return await self._answered(ctx, write, work, confirmation, challenge_id)
        if ctx.client.asks_first(routine=False):
            return await self._ask(ctx, write, confirmation)
        return await work()

    async def _ask(
        self, ctx: CallContext, write: Write, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        question = await write.question()
        if isinstance(question, ToolEnvelope):
            return question
        if not confirmation.supported:
            return ToolEnvelope.because(ReasonCode.CONFIRMATION_UNSUPPORTED)
        if not self.limiter.try_mint(ctx.client):
            return ToolEnvelope.because(ReasonCode.CHALLENGE_MINT_LIMITED)
        binding = ChallengeBinding(
            ctx.client.client_id,
            ctx.tool,
            args_digest(write.arguments),
            ConfirmationKind.SOFT,
            (),
            _NO_POLICY,
            ctx.claims.session_id,
        )
        try:
            challenge = self.challenges.issue(binding, question)
        except ChallengeBusyError as busy:  # another session's question waits for the button
            self.limiter.refund_mint(ctx.client)
            return ToolEnvelope.because(busy.reason)
        with self.telemetry.bound(challenge_id=challenge.challenge_id):
            await self._record(ctx, AuditEvent.MINTED, challenge.challenge_id)
        return PendingConfirmation.of(challenge, self.clock.now())

    async def _answered(
        self,
        ctx: CallContext,
        write: Write,
        work: Callable[[], Awaitable[ToolEnvelope]],
        confirmation: ConfirmationRound,
        challenge_id: ChallengeId,
    ) -> ToolOutcome:
        """A later round: a yes does the write, once; no answer asks the question once more."""
        client_id, digest = ctx.client.client_id, args_digest(write.arguments)
        # A write takes no idempotency key: its question, asked once, stands for one.
        question = ActuationRef(ctx.request_id, IdempotencyKey(challenge_id), digest)
        try:
            challenge = self.challenges.retry(challenge_id, client_id, ctx.tool, digest)
            if confirmation.answer is SoftAnswer.DECLINED:
                self.challenges.cancel(challenge_id)
                await self._record(
                    ctx, AuditEvent.DECLINED, challenge_id, ReasonCode.CONFIRMATION_DECLINED
                )
                return ToolEnvelope.because(ReasonCode.CONFIRMATION_DECLINED)
            if confirmation.answer is not SoftAnswer.ACCEPTED:
                return PendingConfirmation.of(challenge, self.clock.now())
            self.challenges.consume(challenge_id)
        except ChallengeError as error:
            charged = self.guard.charge(ctx)  # no retry after all: it pays like any call
            if charged is not None:
                return charged
            await self._record(ctx, AuditEvent.REFUSED, challenge_id, error.reason)
            used_up = error.reason is ReasonCode.CHALLENGE_UNKNOWN
            say = self.answers.told(client_id, question) if used_up else None
            return ToolEnvelope.because(error.reason, say=say)
        with self.answers.underway(client_id, question):
            self.limiter.refund_mint(ctx.client)  # the cap counts questions nobody said yes to
            await self._record(ctx, AuditEvent.CONSUMED, challenge_id)
            # What stays when the caller hangs up in the middle: it may have been written.
            answer = ToolEnvelope.because(ReasonCode.EXECUTION_FAILED)
            try:
                answer = await work()
            finally:
                self.answers.keep_words(client_id, question, answer)
            return answer

    async def _record(
        self,
        ctx: CallContext,
        event: AuditEvent,
        challenge_id: ChallengeId,
        reason: ReasonCode | None = None,
    ) -> None:
        """One CHALLENGE record, after the fact: a lost one is reported, and the answer stands.

        It never holds the question, which says what was dictated.
        """
        counted = event in (AuditEvent.MINTED, AuditEvent.CONSUMED)
        record = AuditRecord(
            at=self.clock.now(),
            kind=AuditKind.CHALLENGE,
            event=event,
            request_id=ctx.request_id,
            client_id=ctx.client.client_id,
            client_kind=ctx.client.kind,
            session_id=ctx.claims.session_id,
            tool=ctx.tool,
            reason=reason,
            challenge_id=challenge_id,
            confirm=ctx.client.own_rule() if counted else None,
        )
        await record_within(self.audit, record, self.clock, self.telemetry)


# ---------------------------------------------------------------------------------- the questions

_NUMBER = re.compile(r"[$£€]?\d+(?:[.,:/]\d+)*%?")
"""A number with the marks that are part of it: "1.5", "8:30", "1/2", "£20", "2%"."""

_OPENING = '"([{\u201c\u2018\u00ab'
_CLOSING = '.,;:!?")]}\u201d\u00bb'


def _dictated(text: str) -> str | None:
    """What was dictated as a question says it back, or None when it says "that" instead.

    A phrase, as `spoken_name` has it, but nothing that means something may be missing from it. A
    name can lose its marks ("St Mary"); "1.5 kg" said as "1 5 kg" is itself misheard. So a number
    keeps its marks and a list its commas, brackets, quotes and the ends of sentences go, and text
    that would lose anything else ("20 \u00b0C", "mum@example") is not said at all.
    """
    if len(text.splitlines()) > 1:
        return None
    words = unicodedata.normalize("NFKC", text).replace("\u2019", "'").split()
    bare = [word.lstrip(_OPENING).rstrip(_CLOSING) for word in words]
    ends = [word.lstrip(_OPENING)[len(kept) :] for word, kept in zip(words, bare, strict=True)]
    if any(kept[-1:].isdigit() and "." in end for kept, end in zip(bare[:-1], ends, strict=False)):
        return None  # "2. 5 ml": two numbers, or one
    said = " ".join(
        f"{kept}," if "," in end else kept for kept, end in zip(bare, ends, strict=True) if kept
    ).rstrip(",")
    plain = _NUMBER.sub(lambda number: "0" * len(number.group()), said).replace(",", "")
    return said if spoken_name(plain) == plain else None


def note_question(text: str) -> str:
    """`notes_append`: "Shall I note down feed the cat?"."""
    said = _dictated(text)
    return "Shall I note that down?" if said is None else f"Shall I note down {said}?"


def todo_question(done: bool, items: Sequence[str], list_name: str) -> str:
    """`todo_add` and `todo_done`: "Shall I add milk to the shopping list?".

    Of several items it names each, or says how many there are: a yes is a yes to all of them.
    """
    where = list_name if list_name.endswith("list") else f"{list_name} list"
    names = [name for item in items if (name := _dictated(item)) is not None]
    *first, last = names or [""]
    said = f"{', '.join(first)} and {last}" if first else last
    if len(names) < len(items) or len(said) > _MOST_ASKED_ABOUT:
        said = "that" if len(items) == 1 else f"{len(items)} things"
    return f"Shall I {f'tick off {said} on' if done else f'add {said} to'} the {where}?"


def phone_question(
    text: str, person: str, destination: str | None, title: str | None = None
) -> str:
    """`send_to_phone`: "Shall I send the note back by six to Ana's phone?", and where it leads.

    A title is what a phone shows first, so the question says it, or at least that there is one.
    """
    said, place, titled = _dictated(text), _dictated(destination or ""), _dictated(title or "")
    note = "that note" if said is None else f"the note {said}"
    if title is not None:
        note += ", with a title of its own," if titled is None else f", titled {titled},"
    there = "" if destination is None else ", with directions"
    if place is not None:
        there = f"{there} to {place}"
    return f"Shall I send {note} to {person}'s phone{there}?"


def speech_question(text: str, room: str) -> str:
    """`say_in_room`: "Shall I say dinner is ready in the Kitchen?"."""
    return f"Shall I say {_dictated(text) or 'that'} in the {room}?"
