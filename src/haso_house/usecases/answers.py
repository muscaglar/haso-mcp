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
from collections.abc import Mapping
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

    Spoken for `act` and `run_routine`; silent on the fast path, where it answers EVERY miss.
    """
    if tool is EntryPoint.HANDLE_UTTERANCE:
        return ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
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
        # from them any more, and "it changed while you waited" is the truth.
        return ToolEnvelope.because(ReasonCode.POLICY_CHANGED) if confirmed else nothing_there(tool)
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
    whose volume nobody remembers: it may still be silent.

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
        return ToolEnvelope.ok(say=proposed.say or _words(decision), detail=detail)
    say = bounded if report.is_complete else failed_words  # None: those of `some_calls_failed`
    return ToolEnvelope.because(ReasonCode.SOME_CALLS_FAILED, say=say, detail=detail)


def _words(decision: Approved) -> str | None:
    """What a complete run says of what it left out; None: nothing was, and it is silent."""
    if decision.left_out:
        return say_left_out(decision.left_out, len(decision.action.entity_ids))
    if decision.volume_unknown:
        return say_volume_unknown(len(decision.volume_unknown))
    return None


@dataclass(frozen=True, slots=True)
class _Answered:
    """One call that ran: what was asked, what it was answered, and when to forget both."""

    args_digest: ArgsDigest
    envelope: ToolEnvelope
    forget_at: float


@dataclass(frozen=True, slots=True)
class _Underway:
    """One call whose run has begun and not ended; `over` wakes who asked for the same."""

    args_digest: ArgsDigest
    over: asyncio.Event = field(default_factory=asyncio.Event)


class AnswerMemory:
    """The final answer of each call that changed something, or may have, for one replay window.

    Keyed by (client, idempotency key), in memory only, bounded. A refusal, a miss, a run in
    which nothing can have changed and a dry run are never kept, so each of them is evaluated
    again. The executor's own replay book stays behind it: whatever this memory has lost, nothing
    runs twice. It also knows which calls are RUNNING: their answer is waited for, not asked anew.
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
        """Note that the run of this call is about to begin; `over` must follow."""
        self._underway.setdefault((client_id, ref.idempotency_key), _Underway(ref.args_digest))

    def over(self, client_id: ClientId, ref: ActuationRef) -> None:
        """Note that the run of this call has ended, or never began, once its answer is kept."""
        run = self._underway.pop((client_id, ref.idempotency_key), None)
        if run is not None:
            run.over.set()

    async def settled(self, client_id: ClientId, ref: ActuationRef) -> None:
        """Wait while the very same call is still running: its answer is about to be kept."""
        run = self._underway.get((client_id, ref.idempotency_key))
        if run is not None and run.args_digest == ref.args_digest:
            await run.over.wait()

    def told(self, client_id: ClientId, ref: ActuationRef) -> str | None:
        """What became of a call the person has confirmed already, in words; None: nothing ran.

        For the retry of a confirmation that is used up. "I've left things as they are" would be
        untrue of a call that was carried out and whose answer was lost.
        """
        key = (client_id, ref.idempotency_key)
        run, done = self._underway.get(key), self._answers.get(key)
        if run is not None and run.args_digest == ref.args_digest:
            return STILL_AT_IT
        if done is None or done.args_digest != ref.args_digest:
            return None
        if self._clock.monotonic() >= done.forget_at:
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
        self._telemetry.count(MetricName.IDEMPOTENT_REPLAYS)
        answer = earlier.envelope
        return replace(answer, detail={**(answer.detail or {}), "replayed": True})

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
        """
        now = self._clock.monotonic()
        for key in [key for key, kept in self._answers.items() if now >= kept.forget_at]:
            del self._answers[key]
        if report.touched_ids and not report.replayed:
            key = (client_id, ref.idempotency_key)
            forget_at = dispatched + REPLAY_WINDOW_S
            self._answers[key] = _Answered(ref.args_digest, answer, forget_at)
            self._answers.move_to_end(key)
            while len(self._answers) > self._capacity:
                self._answers.popitem(last=False)
        return answer
