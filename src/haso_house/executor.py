"""The executor: an `ApprovedAction` becomes one service call per entity, and an audit record.

It is the only caller of the actuation role (`ServiceCaller`). Five rules, each with a test:

1. It runs nothing its `ApprovalSeal` does not cover: only the policy engine can approve.
2. A repeated (client, idempotency key, argument digest) is answered from memory for 60 seconds
   and calls nothing; the same key with another digest is refused.
3. Every entity gets its own call with its own time limit, at most four at a time, and one
   entity's failure is that entity's outcome: it never stops the others.
4. The run is a task the executor OWNS. It is shielded from the caller's cancellation, so a client
   that hangs up does not leave half a routine done, and `aclose` drains it at shutdown.
5. The EXECUTION audit record is written inside that task, so it exists even when nobody is left
   to receive the report; whatever becomes of that write, the report of what changed stands.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

from haso_house.domain import (
    ApprovalSeal,
    ApprovedAction,
    ArgsDigest,
    AuditKind,
    AuditRecord,
    CallStatus,
    ClientId,
    EntityOutcome,
    Evidence,
    ExecutionReport,
    ForgedApprovalError,
    IdempotencyKey,
    InvalidValueError,
    ServiceCall,
    SoftConfirmation,
)
from haso_house.ports import (
    ActuationBlockedError,
    AuditSink,
    AuditWriteError,
    Clock,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseUnavailableError,
    IdempotencyConflictError,
    LogEvent,
    MetricName,
    ServiceCaller,
    SpanName,
    Telemetry,
    Token,
    fits,
    wait_at_most,
)

_AUDIT_WRITE_LIMIT_S = 2.0
"""How long a run waits for its EXECUTION record. A local append that needs longer is failing."""
_CANCELLED = "cancelled"
"""The error code an entity keeps when its call was cancelled before it ended."""


@dataclass(frozen=True, slots=True)
class _Remembered:
    """One idempotency key the executor has seen: its arguments, its run, and when to forget it."""

    args_digest: ArgsDigest
    run: asyncio.Task[ExecutionReport]
    forget_at: float


class _ReplayBook:
    """The idempotency memory, keyed by (client, idempotency key), on the monotonic clock.

    The client id comes from the approval, never from an argument, so one client can neither
    replay nor block another client's key. A run still in flight is never forgotten, whatever
    the window: forgetting it would let a retry start the same action a second time.
    """

    def __init__(self, clock: Clock, window_s: float) -> None:
        self._clock = clock
        self._window_s = window_s
        self._entries: dict[tuple[ClientId, IdempotencyKey], _Remembered] = {}

    def lookup(self, action: ApprovedAction) -> _Remembered | None:
        """Forget the runs whose window is over, then return what the action's key still holds."""
        now = self._clock.monotonic()
        for key, entry in list(self._entries.items()):
            if entry.run.done() and now >= entry.forget_at:
                del self._entries[key]
        return self._entries.get((action.client_id, action.ref.idempotency_key))

    def remember(self, action: ApprovedAction, run: asyncio.Task[ExecutionReport]) -> None:
        """Remember `run` as the answer to the action's key, for one window from NOW (dispatch)."""
        forget_at = self._clock.monotonic() + self._window_s
        key = (action.client_id, action.ref.idempotency_key)
        self._entries[key] = _Remembered(action.ref.args_digest, run, forget_at)


class Executor:
    """Runs approved actions through a `ServiceCaller`. Implements the `ActionRunner` port.

    Create one in the composition root and give it the seal (never the minter). At shutdown call
    `aclose` once the adapters have stopped taking calls and BEFORE the Home Assistant link and
    the audit sink stop: a run in flight needs both. With the default limits a run lasts at most
    20 s: twelve entities, four at a time, 6 s each, then 2 s for its audit record.

    `call_timeout_s` is a BACKSTOP: keep it strictly longer than the caller's own limit
    (`VoiceHa`'s `call_timeout_s`). Were the two equal, this timer would fall due first and cancel
    the link's request, and the link would report no timeout: a dead `call_service` would vanish
    from its telemetry.
    """

    def __init__(
        self,
        caller: ServiceCaller,
        seal: ApprovalSeal,
        audit: AuditSink,
        clock: Clock,
        telemetry: Telemetry,
        *,
        call_timeout_s: float = 6.0,
        replay_window_s: float = 60.0,
        max_concurrent: int = 4,
    ) -> None:
        if call_timeout_s <= 0 or replay_window_s < 0 or max_concurrent < 1:
            raise InvalidValueError("an executor needs a positive time limit and room for a call")
        self._caller = caller
        self._seal = seal
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry
        self._call_timeout_s = call_timeout_s
        self._max_concurrent = max_concurrent
        self._replays = _ReplayBook(clock, replay_window_s)
        self._in_flight: set[asyncio.Task[ExecutionReport]] = set()
        self._closed = False

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Run every call of `action`, one call per entity, and report each outcome.

        No entity's failure raises: it is an `EntityOutcome`. Cancelling the caller abandons the
        wait and nothing else; the run goes on, is audited, and still answers a retry.

        Raises:
            ForgedApprovalError: The action was not minted under this executor's seal.
            HouseUnavailableError: `aclose` has begun. Nothing was called.
            IdempotencyConflictError: The key was already used with other arguments.
        """
        if not self._seal.covers(action):
            self._telemetry.event(LogEvent.EXECUTOR_FORGED_APPROVAL)
            raise ForgedApprovalError("this approval was not minted under the executor's seal")
        if self._closed:
            # A run started now would have no owner left to await it.
            raise HouseUnavailableError("the executor is closed and starts nothing new")
        earlier = self._replays.lookup(action)
        if earlier is None:
            return await asyncio.shield(self._start(action))
        if earlier.args_digest != action.ref.args_digest:
            self._telemetry.event(LogEvent.EXECUTOR_IDEMPOTENCY_CONFLICT)
            raise IdempotencyConflictError("the idempotency key was used with other arguments")
        return await self._replay(action, earlier)

    async def aclose(self) -> None:
        """Refuse new work, then wait for the runs still in flight; at once when there are none.

        Each run is bounded by its own time limits, so this needs none. Cancelling `aclose` cancels
        those runs: each still records what it HAD changed, and is awaited before that rises.
        """
        self._closed = True
        await asyncio.gather(*self._in_flight, return_exceptions=True)

    def _start(self, action: ApprovedAction) -> asyncio.Task[ExecutionReport]:
        # The task inherits the caller's bound telemetry context and current span, so the run's
        # log lines carry the request's identifiers even after the caller has gone.
        run = asyncio.create_task(self._run(action), name=f"executor-run-{action.decision_id}")
        self._in_flight.add(run)
        run.add_done_callback(self._in_flight.discard)
        self._replays.remember(action, run)
        return run

    async def _run(self, action: ApprovedAction) -> ExecutionReport:
        started_at, began = self._clock.now(), self._clock.monotonic()
        singles = [call.for_entity(target) for call in action.calls for target in call.entity_ids]
        outcomes = [  # what each entity keeps until its own call has ended
            EntityOutcome(single.entity_ids[0], single.service, CallStatus.FAILED, _CANCELLED)
            for single in singles
        ]
        with self._telemetry.span(
            SpanName.EXECUTOR_EXECUTE, entity_count=len(action.entity_ids), replayed=False
        ) as span:
            try:
                await self._dispatch(singles, outcomes)
            finally:
                # Also when shutdown cancels the run half way: what it HAD changed is recorded.
                ended_at = self._clock.now()
                report = ExecutionReport(action.decision_id, tuple(outcomes), started_at, ended_at)
                seconds = self._clock.monotonic() - began
                span.set(executed=len(report.executed_ids), failed=len(report.failed_ids))
                await self._write_audit(action, report)
                self._telemetry.observe(MetricName.EXECUTOR_DURATION, seconds)
                self._log_finished(action, report, seconds)
        return report

    async def _replay(self, action: ApprovedAction, earlier: _Remembered) -> ExecutionReport:
        """Answer a repeated request from the first run, joining it if it is still going."""
        began = self._clock.monotonic()
        self._telemetry.count(MetricName.IDEMPOTENT_REPLAYS)
        with self._telemetry.span(
            SpanName.EXECUTOR_EXECUTE, entity_count=len(action.entity_ids), replayed=True
        ) as span:
            report = replace(await asyncio.shield(earlier.run), replayed=True)
            span.set(executed=len(report.executed_ids), failed=len(report.failed_ids))
        self._log_finished(action, report, self._clock.monotonic() - began)
        return report

    async def _dispatch(self, singles: list[ServiceCall], outcomes: list[EntityOutcome]) -> None:
        """Call every entity, at most `max_concurrent` at a time, filing outcomes by position."""
        room = asyncio.Semaphore(self._max_concurrent)

        async def when_there_is_room(place: int, call: ServiceCall) -> None:
            async with room:
                outcomes[place] = await self._call(call)

        async with asyncio.TaskGroup() as group:
            for place, single in enumerate(singles):
                group.create_task(when_there_is_room(place, single))

    async def _call(self, call: ServiceCall) -> EntityOutcome:
        with self._telemetry.span(SpanName.EXECUTOR_CALL, service=call.service) as span:
            status, error_code = await self._attempt(call)
            span.set(status=status)
        self._telemetry.count(MetricName.EXECUTOR_CALLS, service=call.service, status=status)
        if status is not CallStatus.EXECUTED:
            self._telemetry.event(
                LogEvent.EXECUTOR_CALL_FAILED,
                service=call.service,
                status=status,
                error_code=error_code,
            )
        return EntityOutcome(call.entity_ids[0], call.service, status, error_code)

    async def _attempt(self, call: ServiceCall) -> tuple[CallStatus, str | None]:
        try:
            await wait_at_most(self._clock, self._caller.call_service(call), self._call_timeout_s)
        except Exception as error:
            # Deliberately every error, not only the port's own: what goes wrong with one entity
            # is THAT entity's outcome and must not stop the others. Cancellation is not caught.
            return _failure(error)
        return CallStatus.EXECUTED, None

    async def _write_audit(self, action: ApprovedAction, report: ExecutionReport) -> None:
        record = _execution_record(action, report)
        try:
            await wait_at_most(self._clock, self._audit.record(record), _AUDIT_WRITE_LIMIT_S)
        except AuditWriteError:
            # The sink reported its own failure; the entities changed anyway, so the report stands.
            return
        except Exception as error:
            # Cut off, or an error the port does not declare: the sink has reported nothing, so
            # it is reported here. Letting it rise would lose the report of what DID change.
            error_type = _short_code(type(error).__name__)
            self._telemetry.event(
                LogEvent.AUDIT_WRITE_FAILED, kind=AuditKind.EXECUTION, error_type=error_type
            )
            self._telemetry.count(MetricName.AUDIT_WRITE_FAILURES)

    def _log_finished(self, action: ApprovedAction, report: ExecutionReport, took_s: float) -> None:
        self._telemetry.event(
            LogEvent.EXECUTOR_FINISHED,
            executed=len(report.executed_ids),
            failed=len(report.failed_ids),
            duration_ms=round(took_s * 1000, 3),
            replayed=report.replayed,
            services=_dotted_services(action),
        )


_FIXED_CODES: tuple[tuple[tuple[type[Exception], ...], CallStatus, str], ...] = (
    ((TimeoutError, HaRequestTimeoutError), CallStatus.TIMED_OUT, "timeout"),
    # The facade turned away a call that breaks `ServiceCall`'s own invariants (a bug, or
    # tampering) and reported it as blocked, so both layers' block counters agree.
    ((InvalidValueError,), CallStatus.BLOCKED, "malformed_call"),
    ((HouseNotSyncedError,), CallStatus.UNAVAILABLE, "house_not_synced"),
    ((HouseUnavailableError,), CallStatus.UNAVAILABLE, "house_unavailable"),
)


def _failure(error: Exception) -> tuple[CallStatus, str]:
    """Map what a service call raised to a status and a short, stable code. Never a message."""
    if isinstance(error, HaRequestFailedError):
        return CallStatus.FAILED, _short_code(error.code)
    if isinstance(error, ActuationBlockedError):
        return CallStatus.BLOCKED, _short_code(error.rule_id)
    for kinds, status, code in _FIXED_CODES:
        if isinstance(error, kinds):
            return status, code
    return CallStatus.FAILED, _short_code(type(error).__name__)


def _short_code(code: str) -> str:
    """Keep `code` only if it is a short token: an error code is third-party data."""
    return code if fits(code, Token) else "unknown_error"


def _dotted_services(action: ApprovedAction) -> tuple[str, ...]:
    return tuple(sorted({call.service.dotted for call in action.calls}))


def _execution_record(action: ApprovedAction, report: ExecutionReport) -> AuditRecord:
    """The EXECUTION record: who, under which decision, changed what, and what did not change."""
    proof = action.proof
    witnessed = proof if isinstance(proof, Evidence) else None
    return AuditRecord(
        at=report.finished_at,
        kind=AuditKind.EXECUTION,
        request_id=action.ref.request_id,
        client_id=action.client_id,
        tool=action.tool,
        decision_id=action.decision_id,
        tier=action.tier,
        entity_ids=report.executed_ids,
        failed_ids=report.failed_ids,
        services=_dotted_services(action),
        policy_hash=action.policy_hash,
        challenge_id=proof.challenge_id if isinstance(proof, SoftConfirmation) else None,
        evidence_kind=witnessed.kind if witnessed else None,
        evidence_entity=witnessed.entity_id if witnessed else None,
    )
