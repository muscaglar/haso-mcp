"""VoiceHa, OperatorHa and WitnessHa: three narrow roles over the one `HaLink`.

Each implements role ports of `haso_house.ports` (which document every method's errors) and passes
its own time budget to the link. `OperatorHa` only reads and `WitnessHa` only observes: neither has
a method that changes the house, and neither names the request that does.

Actuation is why `VoiceHa` exists. It is the only code that builds `CallService`, the one request
that changes the house, and it does not trust what it is handed. Before a frame leaves it looks
every target up in the CURRENT snapshot and checks, on its own, the NEVER list and (for a script
or a scene, which can do anything) the owner's audited list. They are the same `NeverRules` and
`AuditedTargets` objects the policy engine holds, so a refusal here means the two layers disagree:
it is logged at `error`, counted under `layer="facade"`, and should page someone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from haso_house.domain import (
    AuditedTargets,
    CallService,
    EntityId,
    EntityState,
    FetchHistory,
    FetchLogbook,
    FetchState,
    FetchStatistics,
    FetchSystemLog,
    HaRequest,
    HouseEvent,
    HouseService,
    HouseSnapshot,
    InvalidValueError,
    JsonValue,
    LogbookEntry,
    NeverRules,
    NumericSummary,
    RecogniseSentence,
    Recognition,
    RecorderWindow,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogEntry,
)
from haso_house.ports import (
    ActuationBlockedError,
    Clock,
    HaLink,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    MetricName,
    NeverTierError,
    PolicyLayer,
    Telemetry,
    UnauditedTargetError,
    Unsubscribe,
)

UNKNOWN_TARGET: Final = "unknown_target"
"""Rule id of a target the snapshot does not hold: it cannot be checked, so it is refused."""

MALFORMED_CALL: Final = "malformed_call"
"""Rule id, in telemetry, of a call that breaks the invariants of `ServiceCall` itself."""

_UNAUDITED_RULE_IDS: Final[Mapping[HouseService, str]] = MappingProxyType(
    {
        HouseService.SCRIPT_TURN_ON: "unaudited_script",
        HouseService.SCENE_TURN_ON: "unaudited_scene",
    }
)
_UNAUDITED_FALLBACK: Final = "unaudited_target"

_SHORTEST_USEFUL_READ_S: Final = 0.25
"""A recorder read whose turn comes with less than this left of its budget is not sent.

Reads that arrive a moment apart behind a dead recorder would otherwise each be sent with a
moment to live: a query Home Assistant runs for a caller who has already been told "too slow".
"""


class VoiceHa:
    """`ServiceCaller`, `SentenceRecogniser` and `RecorderReader`: what a voice client may cause.

    Args:
        link: The one connection to Home Assistant.
        house: The registry mirror. Every call is checked against the snapshot it serves NOW,
            not against whatever the policy engine looked at earlier.
        never: The NEVER list. The composition root passes the engine's own object.
        audited: The scripts and scenes the owner reviewed. Again the engine's own object.
        telemetry: Where a refusal of this layer is reported.
        clock: Measures how long a recorder read waited for its turn, so that `read_timeout_s`
            covers the whole read and not only the link's part of it.
        call_timeout_s: How long the link may wait for Home Assistant to accept a service call.
            Keep it BELOW the executor's per-call limit: an outer timer that falls due first
            cancels the request, and the link then reports no `ha.request.timed_out`.
        read_timeout_s: How long a recognition or a recorder read may take.
    """

    def __init__(
        self,
        link: HaLink,
        house: HouseView,
        never: NeverRules,
        audited: AuditedTargets,
        telemetry: Telemetry,
        *,
        clock: Clock,
        call_timeout_s: float = 4.5,
        read_timeout_s: float = 3.0,
    ) -> None:
        self._link = link
        self._house = house
        self._never = never
        self._audited = audited
        self._telemetry = telemetry
        self._call_timeout_s = call_timeout_s
        self._read_timeout_s = read_timeout_s
        self._clock = clock
        self._recorder_turn = asyncio.Lock()

    async def call_service(self, call: ServiceCall) -> None:
        """Re-check every target, then make the call. Nothing is sent unless ALL targets pass.

        The parts of `call` are copied once, checked, and the request is built from those same
        copies, so what was checked is what is sent. Building it runs the invariants of
        `ServiceCall` a second time. Every refusal made here is reported as `ha.voice.blocked`, by
        rule and never by entity. What Home Assistant or the link refuses is NOT: that error
        reaches the caller as it is.

        Raises:
            NeverTierError: A target is on the NEVER list, or is unknown to the snapshot.
            UnauditedTargetError: A script that is no routine, or a scene nobody audited.
            HouseNotSyncedError: The mirror is unsynced, or its snapshot predates the link's
                current connection.
            InvalidValueError: The call does not (or no longer does) satisfy its own invariants.
        """
        request = CallService(self._checked(call))
        await self._link.ask(request, timeout_s=self._call_timeout_s)

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Ask what Home Assistant WOULD do with `text`. Nothing is executed.

        `RecogniseSentence` is a recognise-only request: the codec maps it to the sentence DEBUG
        command and never to the one that processes a sentence. The reply's targets are
        candidates; they reach the house through `call_service` like any other target.
        """
        request = RecogniseSentence(text, language, device_id)
        return await self._link.ask(request, timeout_s=self._read_timeout_s)

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first. One recorder read at a time."""
        return await self._read_recorder(FetchHistory(window))

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return minimum, maximum and mean per numeric entity. One recorder read at a time."""
        return await self._read_recorder(FetchStatistics(window))

    async def _read_recorder[ReplyT](self, request: HaRequest[ReplyT]) -> ReplyT:
        # A recorder query is the most expensive thing a voice client can cause, so this server
        # keeps at most ONE voice read outstanding at the link. The turn belongs to the facade,
        # so every voice client shares it: the recorder is one database, whoever is asking.
        # That is no promise about Home Assistant's side. A read that runs out of time gives its
        # turn up while Home Assistant may still be working on it.
        #
        # The budget runs from the moment a read ARRIVES. Turns go in order of arrival, and the
        # link ends every read ahead within that read's budget, which began earlier. So a turn
        # comes before this read's time is up, and the wait needs no timer of its own. (A timer
        # here would fall due together with the link's. Whenever it won, the link would see a
        # cancellation, report no timeout, and a dead recorder would vanish from its telemetry.)
        budget = self._read_timeout_s
        arrived = self._clock.monotonic()
        async with self._recorder_turn:
            remaining = budget - (self._clock.monotonic() - arrived)
            if remaining < min(budget, _SHORTEST_USEFUL_READ_S):
                # Queued behind a recorder that does not answer. One more query only adds to it.
                raise HaRequestTimeoutError("the read budget ran out in the recorder queue")
            return await self._link.ask(request, timeout_s=remaining)

    def _checked(self, call: ServiceCall) -> ServiceCall:
        """Return `call` rebuilt from parts that passed every check of this layer, or raise.

        The NEVER list is consulted before the call's own invariants, so that a forged call on a
        lock is reported as what it is and not as a malformed value.
        """
        service = call.service
        if type(service) is not HouseService:
            raise self._malformed(None, "a service call must name a member of the frozen table")
        entity_ids, data = self._copied_once(call, service)
        snapshot = self._current_snapshot()
        for entity_id in entity_ids:
            refusal = self._refusal(service, entity_id, snapshot)
            if refusal is not None:
                self._report(refusal.rule_id, service)
                raise refusal
        try:
            return ServiceCall(service, entity_ids, data)
        except InvalidValueError:
            self._report(MALFORMED_CALL, service)
            raise

    def _copied_once(
        self, call: ServiceCall, service: HouseService
    ) -> tuple[tuple[EntityId, ...], dict[str, JsonValue]]:
        """Read the targets and the data of `call` ONCE, into objects nobody else holds.

        Everything after this works on the copies, so a part that answers differently the second
        time it is read cannot swap a target in behind the check. Targets and data keys decide
        WHERE a call lands, so each must be exactly a `str`: a subclass can compare equal to a
        harmless id in the snapshot's lookup and still be written to the wire as another.
        """
        try:
            entity_ids, data = tuple(call.entity_ids), dict(call.data)
        except (TypeError, ValueError) as error:
            raise self._malformed(service, "a call needs a target list and a data map") from error
        if any(type(part) is not str for part in (*entity_ids, *data)):
            raise self._malformed(service, "every target and every data key must be a plain string")
        return entity_ids, data

    def _current_snapshot(self) -> HouseSnapshot:
        snapshot = self._house.snapshot()
        connection_id = self._link.connection_id
        if connection_id is not None and connection_id != snapshot.connection_id:
            # Entity ids can change hands while the link is down. A picture loaded over an
            # earlier connection proves nothing about who answers to an id today.
            raise HouseNotSyncedError("the snapshot predates the current connection")
        return snapshot

    def _refusal(
        self, service: HouseService, entity_id: EntityId, snapshot: HouseSnapshot
    ) -> ActuationBlockedError | None:
        entity = snapshot.entity(entity_id)
        if entity is None:
            return NeverTierError(entity_id, UNKNOWN_TARGET)
        # The NEVER list covers scripts and scenes too: the owner's audit does not outrank it.
        rule = self._never.match(entity)
        if rule is not None:
            return NeverTierError(entity_id, rule.rule_id)
        if not self._audited.permits(service, entity):
            rule_id = _UNAUDITED_RULE_IDS.get(service, _UNAUDITED_FALLBACK)
            return UnauditedTargetError(entity_id, rule_id)
        return None

    def _malformed(self, service: HouseService | None, why: str) -> InvalidValueError:
        """Report a call that should never have been built, and return the error to raise."""
        self._report(MALFORMED_CALL, service)
        return InvalidValueError(why)

    def _report(self, rule_id: str, service: HouseService | None) -> None:
        # Whatever this layer refuses, the layers above should have refused first. The entity id
        # stays out of telemetry (docs/TELEMETRY.md section 6): whoever needs it finds it on the
        # error, and in the audit record the executor writes.
        self._telemetry.event(LogEvent.HA_VOICE_BLOCKED, rule_id=rule_id, service=service)
        self._telemetry.count(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE)


class OperatorHa:
    """`DiagnosticsReader`: read-only diagnostics, on an operator's longer time budget.

    What it returns is RAW. Logbook and system-log messages are text a third party wrote, so the
    operator use case redacts them and marks them untrusted before they leave the server.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 15.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first."""
        return await self._link.ask(FetchHistory(window), timeout_s=self._read_timeout_s)

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return logbook lines inside `window`, oldest first."""
        return await self._link.ask(FetchLogbook(window), timeout_s=self._read_timeout_s)

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return the system log, newest first.

        Home Assistant serves it to administrators only: with any other credential this raises
        `HaRequestFailedError`.
        """
        return await self._link.ask(FetchSystemLog(), timeout_s=self._read_timeout_s)


class WitnessHa:
    """`WitnessFeed`: state changes with their reported origin, plus one live state read.

    The component that decides whether a button was pressed has no way of pressing one. The read
    budget is short because a person stands at the button while the challenge's deadline runs.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 3.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Forward every state change to `listener`; return how to stop.

        Registry changes and the link going up or down are not evidence and are not forwarded.
        The listener runs inside the connection's receive path: it must be quick and must not
        raise. The subscription survives reconnects, as the link's own does.
        """

        def forward_state_changes(event: HouseEvent) -> None:
            if isinstance(event, StateChanged):
                listener(event)

        return self._link.listen(forward_state_changes)

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask Home Assistant, not the mirror, for one entity's state now; None if it has none."""
        return await self._link.ask(FetchState(entity_id), timeout_s=self._read_timeout_s)
