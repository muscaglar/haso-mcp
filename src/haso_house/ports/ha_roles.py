"""Role ports: the narrow slices of Home Assistant that each part of the core may use.

The three facades in `haso_house.ha` implement them over the one `HaLink`:

    VoiceHa     ServiceCaller, SentenceRecogniser, RecorderReader
    OperatorHa  DiagnosticsReader
    WitnessHa   WitnessFeed

A consumer is given the smallest role it needs, by the composition root. The executor can call
services but cannot read a system log; the witness watcher can see events but cannot call a
service. Tests of a consumer use `haso_house.testing.unchecked_ha.UncheckedHa` over a `FakeHaLink`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from haso_house.domain.diagnostics import SystemLogEntry
from haso_house.domain.entities import EntityState
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import LogbookEntry, NumericSummary, RecorderWindow, StateSample
from haso_house.domain.recognition import Recognition
from haso_house.domain.services import ServiceCall
from haso_house.ports.ha_link import HouseError, Unsubscribe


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
    """Recorder reads a voice client may cause. Slow: one at a time, with a short timeout."""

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
