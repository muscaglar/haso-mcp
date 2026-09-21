"""The witness path: turning something the SERVER saw into evidence, and handing it in.

`EntityEdgeWitness` decides whether one state change is a genuine press of the button pinned to
a client, and is the only production code that constructs `Evidence` (a meta-test enforces it).
`WitnessWatcher` is the background service around it: it listens to Home Assistant, shows every
state change to every `WitnessSource`, and offers what comes back to the `EvidenceInbox`. The
inbox is all it holds of the challenge ledger: it can offer, and it can do nothing else.

Neither class looks at anything a client sent, and neither decides whether a challenge is
waiting or whether a press came in time: that is the ledger's decision.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence

from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.evidence import EventOrigin, Evidence, EvidenceKind
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId, entity_domain
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import HouseNotSyncedError, HouseView
from haso_house.ports.challenges import EvidenceInbox
from haso_house.ports.client_state import ClientDirectory
from haso_house.ports.ha_link import HouseError
from haso_house.ports.ha_roles import WitnessFeed
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.ports.witness import WitnessSource

_PRESSED = "on"
_RELEASED = "off"

MIN_SETTLE_S = 10.0
"""How long a button must have rested in `off` before its press counts.

It is the contract's floor: configuration may ask for longer, never for less.
"""

EVENT_BACKLOG_LIMIT = 256
"""Most state changes the watcher keeps waiting while a source is busy; more are dropped."""


class EntityEdgeWitness:
    """The v0.1 witness: an off-to-on edge of the `binary_sensor` pinned to a client.

    Only a change TO `on` is a candidate press; a release, or a change on an entity that is
    nobody's pin, is ignored silently. A candidate must pass every rule, and the first one it
    fails is logged and counted as its verdict:

    * `not_local`: Home Assistant did not report the event's origin as LOCAL;
    * `not_an_edge`: the state before was not exactly `off` (on to on, unavailable to on);
    * `not_settled`: it had been `off` for less than `settle_s` seconds;
    * `unconfirmed`: Home Assistant, asked directly, does not say `on`, or cannot be reached.

    The pin is matched by domain, platform and unique id, never by entity id, so it survives a
    rename and an entity that merely carries the pin's old entity id is nobody's pin.

    Raises:
        InvalidValueError: `settle_s` is below `MIN_SETTLE_S`, or is not a finite number.
    """

    def __init__(
        self, feed: WitnessFeed, telemetry: Telemetry, *, settle_s: float = MIN_SETTLE_S
    ) -> None:
        if not MIN_SETTLE_S <= settle_s < math.inf:
            raise InvalidValueError(f"a settle time is {MIN_SETTLE_S} s or longer: {settle_s}")
        self._feed = feed
        self._telemetry = telemetry
        self._settle_s = settle_s

    @property
    def kind(self) -> EvidenceKind:
        """The kind of evidence this source produces."""
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        """Return evidence when `event` is a genuine press of one client's pin, else None.

        Never raises for a Home Assistant failure: the live-state check is bounded by the feed's
        own time limit, and failing it rejects the event.
        """
        pinned = _pinned(event.entity_id, clients, snapshot) if _claims_a_press(event) else None
        if pinned is None:
            return None
        entity, owner = pinned
        verdict = self._broken_rule(event)
        if verdict is None:
            verdict = await self._live_state_disagrees(entity.entity_id)
        if verdict is not None:
            _report_rejected(self._telemetry, self.kind, verdict)
            return None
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
        if (event.fired_at - before.last_changed).total_seconds() < self._settle_s:
            return EvidenceVerdict.NOT_SETTLED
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

    `run` lasts until cancelled. It sees the challenge ledger only as an `EvidenceInbox`, reads
    the client list and takes a fresh snapshot for every event (so a reload or a rename counts at
    once), and keeps going whatever a single event does: an unsynced house, a full backlog or
    a source that raises costs that one event and nothing else. A press of a pin that is lost
    this way is reported as `unconfirmed`; everything else is dropped without a word.
    """

    def __init__(  # noqa: PLR0917  (six collaborators, passed in as the composition root has them)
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
            evidence = await self._ask(source, event, clients, snapshot)
            if evidence is not None:
                self._inbox.offer(evidence)

    async def _ask(
        self,
        source: WitnessSource,
        event: StateChanged,
        clients: Sequence[Client],
        snapshot: HouseSnapshot,
    ) -> Evidence | None:
        try:
            return await source.examine(event, clients, snapshot)
        except Exception:  # a source's bug costs this event, never the watcher: fail closed
            self._lose(event, source.kind)
            return None

    def _lose(self, event: StateChanged, kind: EvidenceKind | None = None) -> None:
        """Give up on an event that could not be examined, and say so if a press was lost with it.

        `kind` names the source that failed; it is None when no source got to see the event.
        """
        if _claims_a_press(event) and self._may_be_a_pin(event.entity_id):
            _report_rejected(self._telemetry, kind, EvidenceVerdict.UNCONFIRMED)

    def _may_be_a_pin(self, entity_id: EntityId) -> bool:
        """Whether `entity_id` is some client's pin or, while the house is unsynced, could be one.

        Without a mirror the pin itself cannot be recognised, so every entity of a pin's domain
        counts: while unsynced, `unconfirmed` is an upper bound on the presses that were lost.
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

    Fails closed twice over: when two clients claim the pin, and when the pin does not resolve
    to exactly this entity (two entities carrying one reference means a corrupt mirror).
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


def _report_rejected(
    telemetry: Telemetry, kind: EvidenceKind | None, verdict: EvidenceVerdict
) -> None:
    telemetry.event(LogEvent.WITNESS_EVIDENCE_REJECTED, evidence_kind=kind, verdict=verdict)
    telemetry.count(MetricName.WITNESS_EVIDENCE, verdict=verdict)
