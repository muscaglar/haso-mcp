"""Home Assistant ports: the ONE link, and the narrow role ports each part of the core is given."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from haso_house.domain import (
    EntityId,
    EntityState,
    ForecastEntry,
    ForecastKind,
    HaConnectionId,
    HaRequest,
    HasoError,
    HouseEvent,
    HouseLocation,
    LogbookEntry,
    NumericSummary,
    Recognition,
    RecorderWindow,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogEntry,
)

type HouseEventListener = Callable[[HouseEvent], None]
"""Called for every event, on the event loop, in the order Home Assistant sent them.

It runs inside the connection's receive path: it must return quickly and must not raise.
"""

type Unsubscribe = Callable[[], None]
"""Stops a listener. Safe to call more than once."""


class HouseError(HasoError):
    """Base of everything that can go wrong between this server and Home Assistant."""

    maybe_done: bool = False
    """The request left and no answer came: what it asked for may have been done all the same."""


class HouseUnavailableError(HouseError):
    """There is no authenticated connection, or it was lost before the reply arrived.

    `maybe_done` tells the two apart. For `CallService` the outcome is UNKNOWN either way; callers
    never retry an actuation on their own.
    """

    def __init__(self, message: str, *, maybe_done: bool = False) -> None:
        super().__init__(message)
        self.maybe_done = maybe_done


class HaRequestFailedError(HouseError):
    """Home Assistant answered with an error.

    `code` is its short error code (its free-text message is not carried), or one of this
    server's own: `codec_refused_request` (nothing was sent), `undecodable_reply`,
    `entity_unavailable` (a target's device is `unavailable`: nothing was sent).
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"Home Assistant refused the request: {code}")
        self.code = code


class HaRequestTimeoutError(HouseError):
    """No reply arrived within the time the caller allowed. The outcome is unknown."""

    maybe_done = True


class HaLink(Protocol):
    """One authenticated, self-healing connection to Home Assistant (`haso_house.ha.link`).

    Its `run` lifecycle belongs to the composition root and is not part of this port.
    """

    @property
    def connection_id(self) -> HaConnectionId | None:
        """The current connection, or None while disconnected. A reconnect yields a new id."""
        ...

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        """Send one request and return its typed reply, waiting at most `timeout_s` seconds.

        Requests may overlap. Cancelling the caller, or running out of time, abandons the wait;
        it does not un-send a frame that already left.

        Raises:
            HouseUnavailableError: Not connected, or the connection dropped mid-request, which
                is `maybe_done`.
            HaRequestFailedError: Home Assistant answered with an error.
            HaRequestTimeoutError: No reply within `timeout_s`.
        """
        ...

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        """Register `listener` for state changes, registry changes and `LinkUp` / `LinkDown`.

        The subscription survives reconnects. A listener added while connected gets no `LinkUp`
        for the connection already in place; check `connection_id` instead.
        """
        ...


# Role ports: the narrow slices of Home Assistant that the facades in `haso_house.ha` implement.


class ActuationBlockedError(HouseError):
    """The actuation facade's own re-check refused a call the policy engine had approved.

    Never retried. `rule_id` is a NEVER rule id, or `unknown_target`, `unaudited_script`,
    `unaudited_scene`, `scene_changed`.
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

        Every target is re-checked against the current snapshot first; if one fails, nothing is
        sent.

        Raises:
            NeverTierError: A target is on the NEVER list, or is unknown to the snapshot.
            UnauditedTargetError: A script or scene that is not on the audited list.
            InvalidValueError: The call breaks `ServiceCall`'s invariants. Nothing was sent.
            HouseNotSyncedError: The registry mirror has not synced since the last reconnect.
            HaRequestFailedError: `entity_unavailable`: a target's state is `unavailable`, so
                Home Assistant would accept the call and do nothing. Nothing was sent.
            HouseError: Any of the three that `HaLink.ask` raises.
        """
        ...


class SentenceRecogniser(Protocol):
    """Sentence matching without execution, for the fast path."""

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Return what Home Assistant WOULD do with `text`. Nothing is executed.

        `device_id` is the device of the caller's anchor entity; it gives a sentence without an
        area its area.

        Raises:
            InvalidValueError: Empty or over-long text.
            HouseError: Any of the three that `HaLink.ask` raises.
        """
        ...


class RecorderReader(Protocol):
    """Recorder reads a voice client may cause. Slow: one at a time, within the voice budget.

    The budget covers the wait for a turn too: a read whose turn comes too late is never sent.
    Both reads raise the three errors of `HaLink.ask`.
    """

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first."""
        ...

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return minimum, maximum and mean per numeric entity; entities without data are absent."""
        ...


class DiagnosticsReader(Protocol):
    """Read-only diagnostics for operators. Results are RAW: the use case redacts them.

    Every read raises the three errors of `HaLink.ask`, within the operator time budget.
    """

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first."""
        ...

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return logbook lines inside `window`, oldest first. Messages are third-party text."""
        ...

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return Home Assistant's system log, newest first. Messages are third-party text."""
        ...


class StateFeed(Protocol):
    """State changes as Home Assistant reports them: all the announcement pull may observe."""

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Register `listener` for every state change, with the origin Home Assistant reported.

        Like a `HouseEventListener`, it must return quickly and must not raise.
        """
        ...


class WitnessFeed(StateFeed, Protocol):
    """What the witness watcher may observe: the state changes, and one live state."""

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask Home Assistant, not the mirror, for one entity's state right now.

        Raises:
            HouseError: Any of the three that `HaLink.ask` raises.
        """
        ...


class WeatherReader(Protocol):
    """The forecast of the ONE weather entity policy.yaml names (`WeatherHa`), and nothing else.

    A caller picks the KIND of forecast. It has no way to name a domain, a service or an entity.
    """

    async def forecast(self, kind: ForecastKind) -> tuple[ForecastEntry, ...]:
        """Return the configured entity's forecast as typed entries, earliest first, capped.

        Raises:
            HouseError: Any of the three that `HaLink.ask` raises; `HouseNotSyncedError` while
                the mirror serves no snapshot; `HouseUnavailableError` when the reference
                resolves to no weather entity, or to several.
        """
        ...


class LocationReader(Protocol):
    """Where the house is (`LocationHa`): Home Assistant's own configuration, and nothing else.

    A caller asks and names nothing, so there is nothing a caller could aim.
    """

    async def location(self) -> HouseLocation:
        """Return the location Home Assistant's core configuration holds, coordinates unrounded.

        Raises:
            HouseError: Any of the three that `HaLink.ask` raises; a configuration with no
                usable latitude and longitude is `HaRequestFailedError("undecodable_reply")`.
        """
        ...
