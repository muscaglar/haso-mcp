"""The witness path: turning something the SERVER saw into evidence, and handing it in.

This is the only production code that constructs `Evidence` (a meta-test enforces it). Whether a
challenge is waiting, and whether a press came in time, is the ledger's decision, not made here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from haso_house.domain import (
    Client,
    DebouncedPress,
    Entity,
    EntityId,
    EventOrigin,
    Evidence,
    EvidenceKind,
    HouseSnapshot,
    StateChanged,
    entity_domain,
)
from haso_house.ports import (
    ClientDirectory,
    EvidenceInbox,
    EvidenceVerdict,
    HouseError,
    HouseNotSyncedError,
    HouseView,
    LogEvent,
    MetricName,
    Telemetry,
    WitnessFeed,
    WitnessSource,
)

_PRESSED = "on"
_RELEASED = "off"

MIN_SETTLE_S = 2.0
"""The debounce: seconds a button must have rested in `off` before its press counts.

Long enough for contact bounce, a chattering wireless button and a held one; short enough for a
person who confirms one action and asks for the next. Fixed by the contract, not a setting.
"""

EVENT_BACKLOG_LIMIT = 256
"""Most state changes the watcher keeps waiting while a source is busy; more are dropped."""


class EntityEdgeWitness:
    """The v0.1 witness: an off-to-on edge of the `binary_sensor` pinned to a client.

    A candidate press is logged and counted under the first rule it fails; anything that is not
    a change to `on` of somebody's pin is ignored silently.
    """

    def __init__(self, feed: WitnessFeed, telemetry: Telemetry) -> None:
        self._feed = feed
        self._telemetry = telemetry

    @property
    def kind(self) -> EvidenceKind:
        """The kind of evidence this source produces."""
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | DebouncedPress | None:
        """Return evidence when `event` is a genuine press of one client's pin, else None.

        A press that ONLY the debounce rejects comes back as a `DebouncedPress`, never as
        evidence. Never raises for a Home Assistant failure: a failed live-state check rejects.
        """
        pinned = _pinned(event.entity_id, clients, snapshot) if _claims_a_press(event) else None
        if pinned is None:
            return None
        entity, owner = pinned
        verdict = self._broken_rule(event)
        if verdict is None:
            verdict = await self._live_state_disagrees(entity.entity_id)
        if verdict is None and _rested_s(event) < MIN_SETTLE_S:
            verdict = EvidenceVerdict.DEBOUNCED  # checked LAST: nothing else is wrong with it
        if verdict is not None:
            # The watcher's task has no request: the pin's owner is the only identifier there is.
            with self._telemetry.bound(client_id=owner.client_id):
                _report_rejected(self._telemetry, self.kind, verdict)
            too_soon = verdict is EvidenceVerdict.DEBOUNCED
            return DebouncedPress(owner.client_id, event.fired_at) if too_soon else None
        return Evidence(
            kind=self.kind,
            client_id=owner.client_id,
            witness=entity.ref,
            entity_id=entity.entity_id,
            observed_at=event.fired_at,
            origin=event.origin,
        )

    def _broken_rule(self, event: StateChanged) -> EvidenceVerdict | None:
        """The first rule the event itself breaks. Origin comes first: it is the alarming one."""
        if event.origin is not EventOrigin.LOCAL:
            return EvidenceVerdict.NOT_LOCAL
        before = event.old_state
        if before is None or before.state != _RELEASED:
            return EvidenceVerdict.NOT_AN_EDGE
        return None

    async def _live_state_disagrees(self, entity_id: EntityId) -> EvidenceVerdict | None:
        """Ask Home Assistant itself: a forged event has no real state behind it."""
        try:
            live = await self._feed.current_state(entity_id)
        except HouseError:
            return EvidenceVerdict.UNCONFIRMED
        if live is None or live.state != _PRESSED:
            return EvidenceVerdict.UNCONFIRMED
        return None


class WitnessWatcher:
    """The background service that feeds state changes to the witness sources.

    An unsynced house, a full backlog or a source that raises costs that one event only; a press
    of a pin lost this way is reported as `unconfirmed`.
    """

    def __init__(
        self,
        feed: WitnessFeed,
        sources: Sequence[WitnessSource],
        inbox: EvidenceInbox,
        clients: ClientDirectory,
        house: HouseView,
        telemetry: Telemetry,
    ) -> None:
        self._feed = feed
        self._sources = tuple(sources)
        self._inbox = inbox
        self._clients = clients
        self._house = house
        self._telemetry = telemetry

    async def run(self) -> None:
        """Watch the feed until cancelled; cancelling unsubscribes."""
        backlog: asyncio.Queue[StateChanged] = asyncio.Queue(maxsize=EVENT_BACKLOG_LIMIT)

        def enqueue(event: StateChanged) -> None:
            # Runs inside the connection's receive path: quick, and it never raises.
            try:
                backlog.put_nowait(event)
            except asyncio.QueueFull:
                self._lose(event)

        unsubscribe = self._feed.watch(enqueue)
        try:
            while True:
                await self._handle(await backlog.get())
        finally:
            unsubscribe()

    async def _handle(self, event: StateChanged) -> None:
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            self._lose(event)
            return
        clients = self._clients.everyone()
        for source in self._sources:
            seen = await self._ask(source, event, clients, snapshot)
            if seen is not None:
                with self._telemetry.bound(client_id=seen.client_id):
                    if isinstance(seen, Evidence):
                        self._inbox.offer(seen)
                    else:
                        self._inbox.debounced(seen)

    async def _ask(
        self,
        source: WitnessSource,
        event: StateChanged,
        clients: Sequence[Client],
        snapshot: HouseSnapshot,
    ) -> Evidence | DebouncedPress | None:
        try:
            return await source.examine(event, clients, snapshot)
        except Exception as error:  # a source's bug costs this event, never the watcher
            failed = LogEvent.WITNESS_SOURCE_FAILED
            self._telemetry.event(
                failed, error_type=type(error).__name__, evidence_kind=source.kind
            )
            return None

    def _lose(self, event: StateChanged) -> None:
        """Give up on an event no source got to see, and say so if a press was lost with it."""
        if _claims_a_press(event) and self._may_be_a_pin(event.entity_id):
            _report_rejected(self._telemetry, None, EvidenceVerdict.UNCONFIRMED)

    def _may_be_a_pin(self, entity_id: EntityId) -> bool:
        """Whether `entity_id` is some client's pin or, while the house is unsynced, could be one.

        Unsynced, every entity of a pin's domain counts: `unconfirmed` is then an upper bound.
        """
        clients = self._clients.everyone()
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            domain = entity_domain(entity_id)
            pins = (client.witness_pin for client in clients)
            return any(pin is not None and pin.domain == domain for pin in pins)
        return _pinned(entity_id, clients, snapshot) is not None


def _pinned(
    entity_id: EntityId, clients: Sequence[Client], snapshot: HouseSnapshot
) -> tuple[Entity, Client] | None:
    """The entity behind `entity_id` and the ONE client it is pinned to; None for anything else.

    None too when two clients claim the pin, or when the pin resolves to another entity.
    """
    entity = snapshot.entity(entity_id)
    if entity is None:
        return None
    owners = [client for client in clients if client.witness_pin == entity.ref]
    if len(owners) != 1 or snapshot.by_ref(entity.ref) != entity:
        return None
    return entity, owners[0]


def _claims_a_press(event: StateChanged) -> bool:
    return event.new_state is not None and event.new_state.state == _PRESSED


def _rested_s(event: StateChanged) -> float:
    """Seconds the button had been in the state it left; an event with no state before: none."""
    before = event.old_state
    return 0.0 if before is None else (event.fired_at - before.last_changed).total_seconds()


def _report_rejected(
    telemetry: Telemetry, kind: EvidenceKind | None, verdict: EvidenceVerdict
) -> None:
    telemetry.event(LogEvent.WITNESS_EVIDENCE_REJECTED, evidence_kind=kind, verdict=verdict)
    telemetry.count(MetricName.WITNESS_EVIDENCE, verdict=verdict)
