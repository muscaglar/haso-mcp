"""What an actuating call ANSWERS, and the memory of the answers already given.

The envelope of a run, of a dry run and of a refusal is built here, so that "nothing there" and
"too many" read the same whoever says them. A run in which a light could not take all of a look
says so, in `detail.left_out` and in words; so does an `unmute` that left out a player whose
volume nobody remembers, in `detail.volume_unknown`. `AnswerMemory` keeps the final answer of
every call in which something executed: the same call sent again is answered from it BEFORE
anything is proposed, decided, asked or run (docs/CONTRACTS.md section 3).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from haso_house.domain import (
    EMPTY_OBJECT,
    REPLAY_WINDOW_S,
    ActuationRef,
    Approved,
    ArgsDigest,
    ClientId,
    ConfirmationKind,
    Decision,
    EntityAction,
    EntityId,
    EntityLimits,
    EntryPoint,
    ExecutionReport,
    IdempotencyKey,
    JsonObject,
    JsonValue,
    LeftOut,
    LookPart,
    NeedsConfirmation,
    ProposedWork,
    ReasonCode,
    Refused,
    SceneRun,
    ToolEnvelope,
    left_out_detail,
    say_for,
)
from haso_house.ports import Clock, LogEvent, MetricName, Telemetry

MAX_REMEMBERED_ANSWERS = 256
"""Most answers the memory holds; the one not asked for the longest goes first."""

ALREADY_DONE = "I've already done that."
STILL_AT_IT = "I'm still working on that."
"""What the retry of a confirmation that is used up hears of the run it confirmed (`told`)."""

_PART_WORDS = {
    LookPart.BRIGHTNESS: "the brightness",
    LookPart.COLOR_TEMP: "the colour temperature",
    LookPart.COLOR: "the colour",
}


@dataclass(frozen=True, slots=True)
class Proposed:
    """A request resolved on one snapshot: the work, and what only its proposer can say of it.

    `detail` is merged into the `detail` of a run; `say` is spoken after a COMPLETE success only.
    `say_if_clamped` replaces it, as a `partial` answer, when a clamp changed the value: `undo`
    promises the OLD value, so a bounded one is not "Undone.". `volumes_before_mute` is what an
    `undo` of a mute read itself of the players that cannot mute: the volumes, in percent, its
    `unmute` sets back, whatever another client did to the server's memory of them since.
    `sentence`: a person's words asked for it, which a client hands to its language model when
    they are answered `unavailable`.
    """

    work: ProposedWork
    detail: JsonObject = field(default=EMPTY_OBJECT)
    say: str | None = None
    say_if_clamped: str | None = None
    volumes_before_mute: Mapping[EntityId, float] = field(default=MappingProxyType({}))
    sentence: bool = False


def nothing_there(tool: EntryPoint) -> ToolEnvelope:
    """The ONE answer to "nothing there", so that out of scope and absent cannot be told apart.

    Spoken for `act` and `run_routine`, whose word for it is `unknown_routine`; silent on the fast
    path, where it answers EVERY miss.
    """
    if tool is EntryPoint.HANDLE_UTTERANCE:
        return ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    if tool is EntryPoint.RUN_ROUTINE:
        return ToolEnvelope.because(ReasonCode.UNKNOWN_ROUTINE)
    return ToolEnvelope.because(ReasonCode.NO_MATCH)


def too_many(limits: EntityLimits) -> ToolEnvelope:
    """The ONE answer to "too many": the cap, never how many matched (what a caller may not see)."""
    detail: JsonObject = {"limit": limits.witness_max_entities}
    return ToolEnvelope.because(ReasonCode.TOO_MANY_TARGETS, detail=detail)


def refusal_of(
    decision: Refused, tool: EntryPoint, limits: EntityLimits, *, confirmed: bool
) -> ToolEnvelope:
    """What policy's "no" is answered with; `confirmed`: a challenge for these targets was held."""
    if decision.reason is ReasonCode.OUT_OF_SCOPE:
        # Whoever confirmed held a challenge for these very targets: there is nothing to hide
        # from them any more, and "it changed while you waited" is the truth. Not of a routine:
        # its one target is policy's own, and one nobody declared is unknown after a yes too.
        changed = confirmed and tool is not EntryPoint.RUN_ROUTINE
        if changed:
            return ToolEnvelope.because(ReasonCode.POLICY_CHANGED)
        if decision.say is not None and tool is not EntryPoint.HANDLE_UTTERANCE:
            # A scene within the caller's reach, so its being there is no secret (`refused_say`).
            return ToolEnvelope.because(ReasonCode.NO_MATCH, say=decision.say)
        return nothing_there(tool)
    if decision.reason is ReasonCode.NEVER_TIER and decision.blocked:
        return ToolEnvelope.because(decision.reason, detail={"blocked": list(decision.blocked)})
    if decision.reason is ReasonCode.TOO_MANY_TARGETS:
        return too_many(limits)
    return ToolEnvelope.because(decision.reason, say=decision.say)  # policy's words, by the cause


def silent_dry_run(envelope: ToolEnvelope) -> ToolEnvelope:
    """Any answer as a dry run gives it: the same status and reason, marked, and never spoken."""
    return replace(envelope, say=None, detail={**(envelope.detail or {}), "dry_run": True})


def would(
    proposed: Proposed, decision: Decision, tool: EntryPoint, limits: EntityLimits
) -> ToolEnvelope:
    """What a dry run answers once policy has decided: nothing ran, and no challenge was opened.

    A refusal is the refusal a real call gets. A confirmation that WOULD be asked is `ok` with
    `would_need`, because nobody is waiting for one. It names what the real call would name: a
    WITNESS round names no entity before the button is pressed, only how many, so here the
    caller reads back the ids it named itself and the count (the rule of a NEVER refusal).
    """
    if isinstance(decision, Refused):
        return refusal_of(decision, tool, limits, confirmed=False)
    detail: dict[str, JsonValue] = dict(proposed.detail)
    if isinstance(decision, Approved):
        entity_ids, calls = decision.action.entity_ids, decision.action.calls
        services = tuple(dict.fromkeys(call.service for call in calls))
        detail |= _clamped(decision) | _left_out(decision) | _volume_unknown(decision)
    else:
        entity_ids, services = decision.entity_ids, decision.services
        detail["would_need"] = decision.kind.value
    detail["services"] = sorted(service.dotted for service in services)
    work = proposed.work
    if isinstance(work, EntityAction | SceneRun):  # a routine's script is not the caller's
        if isinstance(decision, NeedsConfirmation) and decision.kind is ConfirmationKind.WITNESS:
            detail["count"] = len(entity_ids)
            entity_ids = tuple(i for i in entity_ids if i in work.named_ids)
        detail["would_change"] = sorted(entity_ids)
    return ToolEnvelope.ok(detail=detail)


def _clamped(decision: Approved) -> dict[str, JsonValue]:
    clamp = decision.adjustment
    if clamp is None:
        return {}
    clamped: dict[str, JsonValue] = {"clamp_id": clamp.clamp_id, "requested": clamp.requested}
    return {"clamped": {**clamped, "applied": clamp.applied}}


def _left_out(decision: Approved) -> dict[str, JsonValue]:
    return {"left_out": left_out_detail(decision.left_out)} if decision.left_out else {}


def _volume_unknown(decision: Approved) -> dict[str, JsonValue]:
    unknown = decision.volume_unknown
    return {"volume_unknown": list[JsonValue](unknown)} if unknown else {}


def say_volume_unknown(count: int) -> str:
    """The words of an `unmute` that left out `count` players: no volume of theirs is known.

    Never a name. A request left with nothing to send is refused instead (`volume_unknown`), so
    there was always at least one other target.
    """
    who = "one of them was" if count == 1 else f"{count} of them were"
    return f"Done, but I don't know what volume {who} at. Tell me a volume."


def say_left_out(left_out: LeftOut, targets: int) -> str:
    """The words of a run in which a light could not take all of a look. Never a name.

    `targets` is how many lights the run was for; `left_out` holds those that could not.
    """
    parts = frozenset[LookPart]().union(*left_out.values())
    what = _PART_WORDS[next(iter(parts))] if len(parts) == 1 else "all of that"
    if targets == 1:
        who = "that light"
    elif len(left_out) == targets:
        who = "those lights"
    else:
        who = f"{len(left_out)} of those lights"
    return f"Done, but {who} can't take {what}."


def run_answer(report: ExecutionReport, proposed: Proposed, decision: Approved) -> ToolEnvelope:
    """What work that ran came to: `ok`, `partial` with what failed, or nothing responded.

    A complete run in which a light could not take all of a look is `ok` and SAYS so: the person
    would otherwise not know why that one light stayed white. So is one that left out a player
    whose volume nobody remembers: it may still be silent. And a SENTENCE whose number a clamp
    changed says the number that was set, where a model would word `detail.clamped` itself.

    Nothing answered, yet the house may have done it (`touched_ids`): of a sentence that is
    `partial`, which is final. `unavailable` would send the words on to a language model, which
    asks again under a key of its own, and the next track is skipped twice.
    """
    failed_words = None
    if report.is_total_failure:
        if not (proposed.sentence and report.touched_ids):
            return ToolEnvelope.because(ReasonCode.EXECUTION_FAILED)
        failed_words = say_for(ReasonCode.EXECUTION_FAILED)
    detail: dict[str, JsonValue] = {"replayed": report.replayed, **proposed.detail}
    if isinstance(proposed.work, EntityAction | SceneRun):  # a routine's script is not theirs
        detail |= {"changed": list(report.executed_ids), "failed": list(report.failed_ids)}
    detail |= _clamped(decision) | _left_out(decision) | _volume_unknown(decision)
    bounded = proposed.say_if_clamped if decision.adjustment is not None else None
    if report.is_complete and bounded is None:
        words = proposed.say or _words(decision)
        if words is None and proposed.sentence and isinstance(proposed.work, EntityAction):
            words = _say_clamped(decision)
        return ToolEnvelope.ok(say=words, detail=detail)
    say = bounded if report.is_complete else failed_words  # None: those of `some_calls_failed`
    return ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED, say=say, detail=detail)


def _say_clamped(decision: Approved) -> str | None:
    """The words of a sentence whose number a clamp changed; None: it was set as it was said.

    No model reads that answer, and in silence "heating to 27" would be 23 without a word. The
    number is the FIRST clamped target's: with another one for another target, none is said.
    """
    clamp, calls = decision.adjustment, decision.action.calls
    if clamp is None:
        return None
    them = "it" if len(decision.action.entity_ids) == 1 else "them"
    if any(call.data != calls[0].data for call in calls):
        return f"I've set {them} as far as I may."
    bound = "most" if clamp.applied < clamp.requested else "least"
    return f"I've set {them} to {clamp.applied:g}, the {bound} I may."


def _words(decision: Approved) -> str | None:
    """What a complete run says of what it left out; None: nothing was, and it is silent."""
    if decision.left_out:
        return say_left_out(decision.left_out, len(decision.action.entity_ids))
    if decision.volume_unknown:
        return say_volume_unknown(len(decision.volume_unknown))
    return None


@dataclass(frozen=True, slots=True)
class _Answered:
    """One call that ran: what was asked, what it was answered, and when to forget it.

    Until `forget_at` the same call sent again is answered from it; until `told_until`, which is
    never earlier, the retry of its used-up confirmation is told what became of it.
    """

    args_digest: ArgsDigest
    envelope: ToolEnvelope
    forget_at: float
    told_until: float


@dataclass(slots=True)
class _Underway:
    """One call that is being carried out; the last `over` wakes who asked for the same."""

    args_digest: ArgsDigest
    begun: int = 0
    answer: ToolEnvelope | None = None
    over: asyncio.Event = field(default_factory=asyncio.Event)


class AnswerMemory:
    """The final answer of each call that changed something, or may have, for one replay window.

    Keyed by (client, idempotency key), in memory only, bounded. A refusal, a miss, a run in
    which nothing can have changed and a dry run are never kept, so each of them is evaluated
    again. The executor's own replay book stays behind it: whatever this memory has lost, nothing
    runs twice. It also knows which calls are UNDER WAY: their answer is waited for, not asked
    anew, however long the run takes.
    """

    def __init__(
        self, clock: Clock, telemetry: Telemetry, *, capacity: int = MAX_REMEMBERED_ANSWERS
    ) -> None:
        self._clock = clock
        self._telemetry = telemetry
        self._capacity = capacity
        self._answers: OrderedDict[tuple[ClientId, IdempotencyKey], _Answered] = OrderedDict()
        self._underway: dict[tuple[ClientId, IdempotencyKey], _Underway] = {}

    def begin(self, client_id: ClientId, ref: ActuationRef) -> None:
        """Note that this call is being carried out from now on; ONE `over` must follow.

        A confirmed call begins when its yes is used up, and once more when its run does. A call
        that reuses the key of another one under way is not noted, and its `over` ends nothing.
        """
        key = (client_id, ref.idempotency_key)
        run = self._underway.setdefault(key, _Underway(ref.args_digest))
        if run.args_digest == ref.args_digest:
            run.begun += 1

    def over(self, client_id: ClientId, ref: ActuationRef) -> None:
        """Note that what `begin` noted has ended, or never ran, once its answer is kept."""
        run = self._same(client_id, ref)
        if run is None:
            return
        run.begun -= 1
        if run.begun == 0:
            del self._underway[client_id, ref.idempotency_key]
            run.over.set()

    @contextmanager
    def underway(self, client_id: ClientId, ref: ActuationRef) -> Generator[None]:
        """`begin` now, and `over` however the block is left."""
        self.begin(client_id, ref)
        try:
            yield
        finally:
            self.over(client_id, ref)

    async def given(
        self, client_id: ClientId, ref: ActuationRef, *, dry_run: bool
    ) -> ToolEnvelope | None:
        """What the very same FIRST-round call was answered when it was sent before.

        While that one is under way it is waited for, and its answer comes from the run itself:
        a run may take longer than the window of this memory. Else it is `recall`. None: evaluate
        the call as usual.
        """
        run = None if dry_run else self._same(client_id, ref)
        if run is not None:
            await run.over.wait()
            if run.answer is not None:
                return self._replayed(run.answer)
        return self.recall(client_id, ref, dry_run=dry_run)

    def told(self, client_id: ClientId, ref: ActuationRef) -> str | None:
        """What became of a call the person has confirmed already, in words; None: nothing ran.

        For the retry of a confirmation that is used up. "I've left things as they are" would be
        untrue of a call that was carried out and whose answer was lost.
        """
        if self._same(client_id, ref) is not None:
            return STILL_AT_IT
        done = self._answers.get((client_id, ref.idempotency_key))
        if done is None or done.args_digest != ref.args_digest:
            return None
        if self._clock.monotonic() >= done.told_until:
            return None
        return done.envelope.say or ALREADY_DONE

    def recall(
        self, client_id: ClientId, ref: ActuationRef, *, dry_run: bool
    ) -> ToolEnvelope | None:
        """Answer a FIRST-round call that was carried out before; None: evaluate it as usual.

        The stored answer comes back marked `replayed`; the same key with other arguments is
        `idempotency_conflict`. A dry run is never answered from memory. Ask only once the call
        is admitted: suspension, scope and the rate limit come first, as for any call.
        """
        key = (client_id, ref.idempotency_key)
        earlier = None if dry_run else self._answers.get(key)
        if earlier is None or self._clock.monotonic() >= earlier.forget_at:
            return None
        if earlier.args_digest != ref.args_digest:
            self._telemetry.event(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT)
            return ToolEnvelope.because(ReasonCode.IDEMPOTENCY_CONFLICT)
        self._answers.move_to_end(key)
        return self._replayed(earlier.envelope)

    def keep(
        self,
        client_id: ClientId,
        ref: ActuationRef,
        report: ExecutionReport,
        answer: ToolEnvelope,
        dispatched: float,
    ) -> ToolEnvelope:
        """Keep `answer`, the final one of the run `report` tells of, and hand it back unchanged.

        `dispatched` is the monotonic time just before the executor was asked: the window is the
        executor's own. A replayed report is an answer already kept, or one whose caller hung up.
        Whoever waits for this very run gets its answer, also when nothing can have changed.
        """
        if not report.replayed:
            run = self._same(client_id, ref)
            if run is not None:
                run.answer = answer
            if report.touched_ids:
                self._store(client_id, ref, answer, dispatched + REPLAY_WINDOW_S)
        return answer

    def keep_words(self, client_id: ClientId, ref: ActuationRef, answer: ToolEnvelope) -> None:
        """Keep the answer of something confirmed that is no run, for `told` alone."""
        self._store(client_id, ref, answer, self._clock.monotonic())

    def _store(
        self, client_id: ClientId, ref: ActuationRef, answer: ToolEnvelope, forget_at: float
    ) -> None:
        now, key = self._clock.monotonic(), (client_id, ref.idempotency_key)
        for old in [old for old, kept in self._answers.items() if now >= kept.told_until]:
            del self._answers[old]
        told_until = now + REPLAY_WINDOW_S
        self._answers[key] = _Answered(ref.args_digest, answer, forget_at, told_until)
        self._answers.move_to_end(key)
        while len(self._answers) > self._capacity:
            self._answers.popitem(last=False)

    def _same(self, client_id: ClientId, ref: ActuationRef) -> _Underway | None:
        """The very same call, arguments and all, while it is under way."""
        run = self._underway.get((client_id, ref.idempotency_key))
        return run if run is not None and run.args_digest == ref.args_digest else None

    def _replayed(self, answer: ToolEnvelope) -> ToolEnvelope:
        self._telemetry.count(MetricName.IDEMPOTENT_REPLAYS)
        return replace(answer, detail={**(answer.detail or {}), "replayed": True})
