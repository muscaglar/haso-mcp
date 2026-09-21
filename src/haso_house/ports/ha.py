"""Home Assistant ports: the ONE link, and the narrow role ports each part of the core is given."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from haso_house.domain import (
    EntityId,
    EntityState,
    HaConnectionId,
    HaRequest,
    HasoError,
    HouseEvent,
    LogbookEntry,
    NumericSummary,
    Recognition,
    RecorderWindow,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogEntry,
)

# ------------------------------------------------------------------------------------------------
# The Home Assistant connection port: the ONE link everything else is built over.
#
# There is exactly one connection to Home Assistant per process. It holds the only Home Assistant
# credential, which never leaves it. Nothing talks to this port directly except the three role
# facades in `haso_house.ha` (voice, operator, witness) and the registry mirror; everyone else
# sees the narrow role ports further down. That is what keeps a voice code path
# from ever being able to reach an operator or witness capability.
# ------------------------------------------------------------------------------------------------

type HouseEventListener = Callable[[HouseEvent], None]
"""Called for every event, on the event loop, in the order Home Assistant sent them.

A listener must return quickly and must not raise: it runs inside the connection's receive path.
One that has real work to do puts the event on its own queue and handles it in its own task.
"""

type Unsubscribe = Callable[[], None]
"""Stops a listener. Safe to call more than once."""


class HouseError(HasoError):
    """Base of everything that can go wrong between this server and Home Assistant."""


class HouseUnavailableError(HouseError):
    """There is no authenticated connection, or it was lost before the reply arrived.

    For `CallService` this means the outcome is UNKNOWN: the frame may or may not have been
    acted on. Callers report it as such and never retry an actuation on their own.
    """


class HaRequestFailedError(HouseError):
    """Home Assistant answered with an error.

    Attributes:
        code: Home Assistant's short error code (`not_found`, `unknown_error`, ...). Its free-text
            message is third-party content and is deliberately not carried. Two codes are this
            server's own: `codec_refused_request` (nothing was sent) and `undecodable_reply`.
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"Home Assistant refused the request: {code}")
        self.code = code


class HaRequestTimeoutError(HouseError):
    """No reply arrived within the time the caller allowed. The outcome is unknown."""


class HaLink(Protocol):
    """One authenticated, self-healing connection to Home Assistant.

    The implementation (`haso_house.ha.link`) authenticates in `standalone` or `supervisor` mode,
    correlates replies, reconnects with bounded back-off and restores its subscriptions. Its
    lifecycle (`run` until cancelled) belongs to the composition root and is not part of this
    port. The test double is `haso_house.testing.FakeHaLink`.
    """

    @property
    def connection_id(self) -> HaConnectionId | None:
        """The current connection, or None while disconnected. A reconnect yields a new id."""
        ...

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        """Send one request and return its typed reply, waiting at most `timeout_s`.

        The time limit is the CALLER's, because the same request has different budgets in
        different roles (three seconds for a voice read, fifteen for an operator's). It is
        measured on the injected clock. Requests are independent and may overlap. Cancelling the
        caller, or running out of time, abandons the wait; it does not un-send a frame that
        already left.

        Raises:
            HouseUnavailableError: Not connected, or the connection dropped mid-request.
            HaRequestFailedError: Home Assistant answered with an error.
            HaRequestTimeoutError: No reply within `timeout_s`.
        """
        ...

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        """Register `listener` for state changes, registry changes and `LinkUp` / `LinkDown`.

        The subscription survives reconnects. A listener added while connected does NOT receive a
        `LinkUp` for the connection already in place; check `connection_id` instead.
        """
        ...


# ------------------------------------------------------------------------------------------------
# Role ports: the narrow slices of Home Assistant that each part of the core may use.
#
# The three facades in `haso_house.ha` implement them over the one `HaLink`:
#
#     VoiceHa     ServiceCaller, SentenceRecogniser, RecorderReader
#     OperatorHa  DiagnosticsReader
#     WitnessHa   WitnessFeed
#
# A consumer is given the smallest role it needs, by the composition root. The executor can call
# services but cannot read a system log; the witness watcher can see events but cannot call a
# service. Tests of a consumer use `haso_house.testing.UncheckedHa` over a
# `FakeHaLink`.
# ------------------------------------------------------------------------------------------------


class ActuationBlockedError(HouseError):
    """The actuation facade's own re-check refused a call the policy engine had approved.

    It should be impossible. It means the two layers disagree, so it is logged at `error`, counted
    and reported as `CallStatus.BLOCKED`. It is never retried.

    Attributes:
        entity_id: The target that was refused.
        rule_id: The rule that refused it: a NEVER rule id, or `unknown_target`,
            `unaudited_script`, `unaudited_scene`.
    """

    def __init__(self, entity_id: EntityId, rule_id: str) -> None:
        super().__init__(f"the actuation facade blocked a call ({rule_id})")
        self.entity_id = entity_id
        self.rule_id = rule_id


class NeverTierError(ActuationBlockedError):
    """A target is on the NEVER list, or is unknown to the snapshot and so cannot be checked."""


class UnauditedTargetError(ActuationBlockedError):
    """A script that is no declared routine, or a scene the owner has not audited."""


class ServiceCaller(Protocol):
    """Actuation. The executor is the only caller (a meta-test enforces it)."""

    async def call_service(self, call: ServiceCall) -> None:
        """Make one service call and return once Home Assistant has accepted it.

        The implementation re-checks EVERY target against the current snapshot before a frame
        leaves, independently of the policy engine: the NEVER list, and for a script or a scene
        the owner's audited list (`AuditedTargets`). It sends nothing if any target fails. It
        gives the link the same time limit the executor applies, which bounds the wait anyway.

        Raises:
            NeverTierError: A target is on the NEVER list, or is unknown to the snapshot.
            UnauditedTargetError: A script or scene that is not on the audited list.
            InvalidValueError: The call no longer satisfies `ServiceCall`'s invariants, or its
                parts have the wrong type (a bug or tampering). Nothing was sent.
            HouseNotSyncedError: The registry mirror has not synced since the last reconnect.
            HouseUnavailableError: Not connected, or the connection dropped (outcome unknown).
            HaRequestFailedError: Home Assistant refused the call.
            HaRequestTimeoutError: No reply in time (outcome unknown).
        """
        ...


class SentenceRecogniser(Protocol):
    """Sentence matching without execution, for the fast path."""

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Return what Home Assistant WOULD do with `text`. Nothing is executed.

        The targets in the reply are CANDIDATES only (see `Recognition`). `device_id` is the
        device of the caller's anchor entity; it gives a sentence without an area its area.

        Raises:
            InvalidValueError: Empty or over-long text.
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply in time.
        """
        ...


class RecorderReader(Protocol):
    """Recorder reads a voice client may cause. Slow: one at a time, with a short timeout.

    The voice budget covers the whole read, the wait for a turn included: a read whose turn comes
    too late fails with `HaRequestTimeoutError` without being sent.
    """

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: The recorder did not answer within the voice budget.
        """
        ...

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return minimum, maximum and mean per numeric entity; entities without data are absent.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: The recorder did not answer within the voice budget.
        """
        ...


class DiagnosticsReader(Protocol):
    """Read-only diagnostics for operators. Results are RAW: the use case redacts them."""

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first (operator time budget).

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        ...

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return logbook lines inside `window`, oldest first. Messages are third-party text.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        ...

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return Home Assistant's system log, newest first. Messages are third-party text.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        ...


class WitnessFeed(Protocol):
    """What the witness watcher may observe: state changes with their origin, and one state."""

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Register `listener` for every state change, with the origin Home Assistant reported.

        The listener contract is that of `HouseEventListener`: quick, non-raising.
        """
        ...

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask Home Assistant, not the mirror, for one entity's state right now.

        Evidence is confirmed against this before it is accepted, so that a forged event with no
        real state behind it proves nothing.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply in time.
        """
        ...
