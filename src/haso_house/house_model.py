"""The registry mirror: Home Assistant's registries and states as immutable snapshots.

Resolution, policy and the actuation re-check are pure functions of a `HouseSnapshot`, and this
module is where those snapshots come from. It FAILS CLOSED: a picture of the house that might
predate a rename, a moved entity or a new label is never served. The mirror therefore stops
serving the moment the connection drops, a new connection appears or any registry changes, and
serves again only after registries AND states were loaded in full over the current connection.

A full load is heavy, so the mirror is careful about when it starts one: a burst of registry
changes is waited out and loaded once, and a load that failed is tried again with a back-off.

Besides the facades in `haso_house.ha`, this is the only holder of the raw link. It asks for two
things (registries and states) and listens; it has no way to change the house.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from types import MappingProxyType

from haso_house.domain import (
    EntityState,
    FetchRegistries,
    FetchStates,
    HaConnectionId,
    HouseEvent,
    HouseRegistries,
    HouseSnapshot,
    InvalidValueError,
    LinkDown,
    LinkUp,
    RegistryChanged,
    StateChanged,
)
from haso_house.ports import (
    Clock,
    HaLink,
    HouseNotSyncedError,
    HouseUnavailableError,
    LogEvent,
    MetricName,
    Span,
    SpanName,
    SyncResult,
    Telemetry,
    UnsyncCause,
    wait_at_most,
)

REGISTRY_QUIET_S = 0.5
"""No load starts until the registries have been quiet for this long: a burst costs one load."""

REGISTRY_QUIET_CAP_S = 5.0
"""...but a burst that goes on for longer than this is loaded anyway.

The cap bounds the WAIT, not the outcome: a registry change that arrives while that load is in
flight still supersedes it (fail closed), so registry changes that keep coming faster than one
load takes keep the mirror unsynced. `haso_house_syncs_total{result="superseded"}` climbs then.
"""

RETRY_FIRST_S = 2.0
"""How long after a failed load the first retry comes. Each further one waits twice as long."""

RETRY_MAX_S = 60.0
"""The longest wait between two retries. They go on for as long as the link stays up."""

_MS_PER_SECOND = 1000.0
_NEVER = float("-inf")


@dataclass(frozen=True, slots=True)
class _Load:
    """Everything one full load brought back, and the connection it came over."""

    registries: HouseRegistries
    states: tuple[EntityState, ...]
    connection_id: HaConnectionId


class HouseModel:
    """Mirrors the house and hands out snapshots; implements the `HouseView` port.

    The link's listener does the cheap, safety-relevant half of the work at once and in order:
    it stops the mirror serving, or folds one state change into the next snapshot. The slow half,
    loading registries and states, happens in `run`, which the composition root owns.

    Args:
        link: The one connection to Home Assistant.
        clock: Source of `synced_at`, of durations, waits and the snapshot's age.
        telemetry: Where syncs and their failures are reported.
        sync_timeout_s: Time allowed for ONE full load, both requests together.

    Raises:
        InvalidValueError: `sync_timeout_s` is not positive.
    """

    def __init__(
        self, link: HaLink, clock: Clock, telemetry: Telemetry, *, sync_timeout_s: float = 10.0
    ) -> None:
        if sync_timeout_s <= 0:
            raise InvalidValueError("sync_timeout_s must be positive")
        self._link = link
        self._clock = clock
        self._telemetry = telemetry
        self._sync_timeout_s = sync_timeout_s
        self._snapshot: HouseSnapshot | None = None
        self._synced_monotonic = 0.0
        self._generation = 0
        self._invalidations = 0
        self._registry_changed_at = _NEVER
        self._during_load: list[StateChanged] | None = None
        self._load_wanted = asyncio.Event()

    @property
    def is_synced(self) -> bool:
        """True once registries and states were loaded over the CURRENT connection."""
        return self._snapshot is not None

    def snapshot(self) -> HouseSnapshot:
        """Return the current immutable picture of the house. Cheap; never blocks.

        Raises:
            HouseNotSyncedError: No load has completed since the connection last came up, or a
                registry has changed since the last one did.
        """
        self._report_age()  # first: the age matters most while there is nothing to serve
        if self._snapshot is None:
            raise HouseNotSyncedError("the house has not been loaded over the current connection")
        return self._snapshot

    async def run(self) -> None:
        """Keep the mirror in step with the house until cancelled.

        Loads at once when the link is already up (a listener is not told about a connection
        already in place), then after every `LinkUp` and registry change, and again, with a
        back-off, after a load that failed while the link stayed up. On the way out the listener
        is removed and the snapshot dropped: a mirror that hears of no change must not serve.
        """
        unsubscribe = self._link.listen(self._on_event)
        try:
            if self._link.connection_id is not None:
                self._load_wanted.set()
            retry_s: float | None = None
            while True:
                if await self._news_arrives_within(retry_s):
                    retry_s = None  # news from the link: the back-off starts over
                await self._let_a_burst_pass()
                self._load_wanted.clear()
                if await self._sync():
                    retry_s = RETRY_FIRST_S if retry_s is None else min(retry_s * 2, RETRY_MAX_S)
                else:
                    retry_s = None
        finally:
            unsubscribe()
            self._forget()

    def _on_event(self, event: HouseEvent) -> None:
        """React to the link. Runs inside its receive path: quick, synchronous, never raising."""
        match event:
            case StateChanged():
                self._on_state_changed(event)
            case RegistryChanged():
                self._registry_changed_at = self._clock.monotonic()
                self._stop_serving(UnsyncCause.REGISTRY_CHANGED)
                self._load_wanted.set()
            case LinkUp():
                # Normally a LinkDown came first. If it did not, the old picture goes all the same.
                self._stop_serving(UnsyncCause.LINK_DOWN)
                self._load_wanted.set()
            case LinkDown():
                self._stop_serving(UnsyncCause.LINK_DOWN)

    def _on_state_changed(self, event: StateChanged) -> None:
        if self._during_load is not None:
            self._during_load.append(event)
        elif self._snapshot is not None:
            self._snapshot = _with_change(self._snapshot, event)

    def _stop_serving(self, cause: UnsyncCause) -> None:
        """Fail closed, and make any load that is in flight worthless."""
        self._invalidations += 1
        if self._forget():
            self._telemetry.event(LogEvent.HOUSE_UNSYNCED, cause=cause)

    def _forget(self) -> bool:
        """Drop the snapshot; return whether there was one to drop."""
        if self._snapshot is None:
            return False
        self._snapshot = None
        self._telemetry.gauge(MetricName.HOUSE_ENTITIES, 0)
        return True

    async def _news_arrives_within(self, seconds: float | None) -> bool:
        """Wait until the link asks for a load. False: `seconds` passed first, time to retry."""
        if seconds is None:
            await self._load_wanted.wait()
            return True
        try:
            await wait_at_most(self._clock, self._load_wanted.wait(), seconds)
        except TimeoutError:
            return False
        return True

    async def _let_a_burst_pass(self) -> None:
        """Wait until the registries have been quiet for a moment, but never beyond the cap.

        Home Assistant changes registries in bursts (its own start-up, an integration being
        reloaded). Nothing is served meanwhile; the point is to load once, not once per event.
        """
        at_the_latest = self._clock.monotonic() + REGISTRY_QUIET_CAP_S
        while True:
            load_at = min(self._registry_changed_at + REGISTRY_QUIET_S, at_the_latest)
            if load_at <= self._clock.monotonic():
                return
            await self._clock.sleep(load_at - self._clock.monotonic())

    async def _sync(self) -> bool:
        """Load the house once and serve the result. True: it failed and is worth a retry."""
        connection_id = self._link.connection_id
        if connection_id is None:
            return False  # Nothing is asked of a link that is down; its LinkUp asks again.
        seen = self._invalidations
        started = self._clock.monotonic()
        during_load: list[StateChanged] = []
        self._during_load = during_load
        try:
            with self._telemetry.span(SpanName.HOUSE_SYNC) as span:
                load = await self._load(connection_id, started)
                if seen != self._invalidations:
                    # The house or the connection changed meanwhile, so what came back may
                    # predate that. Worked or not, it is dropped: neither finished nor failed,
                    # and whatever overtook it asks for the next load.
                    span.set(result=SyncResult.SUPERSEDED)
                    self._telemetry.count(MetricName.HOUSE_SYNCS, result=SyncResult.SUPERSEDED)
                    return False
                if isinstance(load, _Load):
                    self._serve(span, load, during_load, started)
                    return False
                if not isinstance(load, HouseUnavailableError):  # the link reports its own loss
                    self._report_failure(span, load)
                return True
        finally:
            self._during_load = None

    async def _load(self, connection_id: HaConnectionId, started: float) -> _Load | Exception:
        """Ask for registries, then states, within one time budget; hand back what went wrong.

        Anything a load raises is handled the same way, whatever it is: serve nothing and try
        again. A decode bug in the link must cost a line in the log, not the whole server.
        """
        try:
            registries = await self._link.ask(FetchRegistries(), timeout_s=self._left(started))
            states = await self._link.ask(FetchStates(), timeout_s=self._left(started))
        except Exception as error:
            return error
        return _Load(registries, states, connection_id)

    def _left(self, started: float) -> float:
        """Seconds of this load's budget that are still unspent."""
        return max(0.0, self._sync_timeout_s - (self._clock.monotonic() - started))

    def _report_failure(self, span: Span, error: Exception) -> None:
        """Report a load that failed on its own account, by class name: a message may quote HA."""
        span.set(result=SyncResult.FAILED)
        self._telemetry.event(LogEvent.HOUSE_SYNC_FAILED, error_type=type(error).__name__)
        self._telemetry.count(MetricName.HOUSE_SYNCS, result=SyncResult.FAILED)
        self._report_age()

    def _report_age(self) -> None:
        """Say how old the last complete picture is, served or not. Silent before the first."""
        if self._generation:
            age_s = self._clock.monotonic() - self._synced_monotonic
            self._telemetry.gauge(MetricName.HOUSE_SNAPSHOT_AGE, age_s)

    def _serve(
        self, span: Span, load: _Load, during_load: list[StateChanged], started: float
    ) -> None:
        self._generation += 1
        snapshot = HouseSnapshot.build(
            entities=load.registries.entities,
            areas=load.registries.areas,
            states=load.states,
            synced_at=self._clock.now(),
            connection_id=load.connection_id,
            generation=self._generation,
        )
        # A reply reaches this task a moment after the link read it, and the link may have
        # dispatched newer state changes in that moment. Replayed in order, they cannot be lost.
        for event in during_load:
            snapshot = _with_change(snapshot, event)
        self._snapshot = snapshot
        self._synced_monotonic = self._clock.monotonic()
        entities = len(snapshot.entities)
        span.set(result=SyncResult.OK, generation=self._generation, entities=entities)
        self._telemetry.event(
            LogEvent.HOUSE_SYNC_FINISHED,
            generation=self._generation,
            entities=entities,
            areas=len(snapshot.areas),
            duration_ms=(self._synced_monotonic - started) * _MS_PER_SECOND,
        )
        self._telemetry.count(MetricName.HOUSE_SYNCS, result=SyncResult.OK)
        self._telemetry.gauge(MetricName.HOUSE_ENTITIES, entities)
        self._report_age()


def _with_change(snapshot: HouseSnapshot, event: StateChanged) -> HouseSnapshot:
    """Return a snapshot with one state change applied; the one given is left as it was."""
    if event.new_state is not None:
        return snapshot.with_state(event.new_state)
    states = {key: state for key, state in snapshot.states.items() if key != event.entity_id}
    return replace(snapshot, states=MappingProxyType(states))
