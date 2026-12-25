"""The roles over `HaLink`: eight facades, each the narrowest view one kind of caller needs.

Only `VoiceHa` builds `CallService`, the one request that changes the house, and it re-checks every
target itself first; the role ports in `haso_house.ports` document each method's errors.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping
from types import MappingProxyType
from typing import Final

from haso_house.domain import (
    TODO_DOMAIN,
    AddTodoItem,
    AgendaWindow,
    AuditedTargets,
    CalendarEvent,
    CallService,
    CompleteTodoItem,
    EntityId,
    EntityRef,
    EntityState,
    FetchHistory,
    FetchLocation,
    FetchLogbook,
    FetchState,
    FetchStatistics,
    FetchSystemLog,
    ForecastEntry,
    ForecastKind,
    GetCalendarEvents,
    GetTodoItems,
    GetWeatherForecast,
    HaRequest,
    HouseEvent,
    HouseLocation,
    HouseService,
    HouseSnapshot,
    InvalidValueError,
    JsonValue,
    LogbookEntry,
    NeverRules,
    NotifyPhone,
    NumericSummary,
    PhonePush,
    RecogniseSentence,
    Recognition,
    RecorderWindow,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogEntry,
    TodoItem,
)
from haso_house.ports import (
    ActuationBlockedError,
    Clock,
    HaLink,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseNotSyncedError,
    HouseUnavailableError,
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
_SCENE_CHANGED: Final = "scene_changed"

ENTITY_UNAVAILABLE: Final = "entity_unavailable"
"""Error code of a call this layer did not send: the target's device does not answer."""

CALL_TIMEOUT_S: Final = 10.0
"""How long a service call may take to be answered: long enough for a slow cloud hub."""

_DEAD: Final = "unavailable"
"""Exactly this state. `unknown` is NOT dead: it is the normal state of a scene that never ran."""


def _is_dead(entity_id: EntityId, snapshot: HouseSnapshot) -> bool:
    """Whether a call on the entity would do nothing.

    Home Assistant would accept it, skip the dead target and answer success, and a person would
    be told it was done. It is `unavailable`, or has no state at all: while Home Assistant starts,
    the registry holds an entity long before its integration has loaded.
    """
    state = snapshot.state(entity_id)
    return state is None or state.state == _DEAD


def reachable(entity_id: EntityId, snapshot: HouseSnapshot) -> EntityId:
    """`entity_id`, or `HouseUnavailableError` while a call on it would do nothing."""
    if _is_dead(entity_id, snapshot):
        raise HouseUnavailableError("the entity is unavailable, so a call would do nothing")
    return entity_id


_SHORTEST_USEFUL_READ_S: Final = 0.25
"""A recorder read whose turn comes with fewer seconds than this left of its budget is not sent."""


class VoiceHa:
    """`ServiceCaller`, `SentenceRecogniser` and `RecorderReader`: what a voice client may cause.

    `call_timeout_s` is THE bound of a service call: Home Assistant answers one only when the
    integration returns, and a cloud hub takes seconds, so an answer inside it is a success
    however late. Keep it BELOW the executor's per-call limit, or the link reports no timeout;
    `read_timeout_s` covers a recorder read's wait for its turn too.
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
        call_timeout_s: float = CALL_TIMEOUT_S,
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

        Raises what `ServiceCaller.call_service` documents; a refusal made HERE is also reported as
        `ha.voice.blocked`, by rule and never by entity. A target whose state is `unavailable`
        is `HaRequestFailedError("entity_unavailable")`, and nothing is sent.
        """
        request = CallService(self._checked(call))
        await self._link.ask(request, timeout_s=self._call_timeout_s)

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Ask what Home Assistant WOULD do with `text`. Nothing is executed.

        The reply's targets are only candidates: they reach the house through `call_service`.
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
        # A recorder query is the most expensive thing a voice client can cause, so every voice
        # client shares ONE turn at the link. The budget runs from ARRIVAL, and the link ends
        # every read ahead within its own, earlier budget, so the wait needs no timer of its own
        # (one here could beat the link's, and a dead recorder would vanish from its telemetry).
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

        The NEVER list comes before the call's own invariants, so a forged call on a lock is
        reported as that and not as a malformed value.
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
        if any(_is_dead(entity_id, snapshot) for entity_id in entity_ids):
            raise HaRequestFailedError(ENTITY_UNAVAILABLE)  # not a block: nothing is reported
        try:
            return ServiceCall(service, entity_ids, data)
        except InvalidValueError:
            self._report(MALFORMED_CALL, service)
            raise

    def _copied_once(
        self, call: ServiceCall, service: HouseService
    ) -> tuple[tuple[EntityId, ...], dict[str, JsonValue]]:
        """Read the targets and the data of `call` ONCE, into objects nobody else holds.

        So a part that reads differently the second time cannot swap a target in behind the check.
        Each id and key must be exactly a `str`: a subclass can equal one id and encode as another.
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
        scene = service is HouseService.SCENE_TURN_ON
        if scene and self._audited.unreviewed(entity, snapshot, self._never) != ():
            return UnauditedTargetError(entity_id, _SCENE_CHANGED)
        return None

    def _malformed(self, service: HouseService | None, why: str) -> InvalidValueError:
        """Report a call that should never have been built, and return the error to raise."""
        self._report(MALFORMED_CALL, service)
        return InvalidValueError(why)

    def _report(self, rule_id: str, service: HouseService | None) -> None:
        # The entity id stays out of telemetry (docs/TELEMETRY.md section 6): it is on the error.
        self._telemetry.event(LogEvent.HA_VOICE_BLOCKED, rule_id=rule_id, service=service)
        self._telemetry.count(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE)


class OperatorHa:
    """`DiagnosticsReader`: read-only diagnostics, on an operator's longer time budget.

    What it returns is RAW third-party text: the operator use case redacts and marks it untrusted.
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

        Administrators only: any other credential raises `HaRequestFailedError`.
        """
        return await self._link.ask(FetchSystemLog(), timeout_s=self._read_timeout_s)


class HouseholdHa:
    """The household mount's one read: a listed calendar's events. It can emit nothing else."""

    def __init__(self, link: HaLink, *, read_timeout_s: float = 6.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    async def calendar_events(
        self, entity_id: EntityId, window: AgendaWindow
    ) -> tuple[CalendarEvent, ...]:
        """Return the events of one calendar inside `window`, reduced to start, end and summary."""
        request = GetCalendarEvents(entity_id, window)
        return await self._link.ask(request, timeout_s=self._read_timeout_s)


class TodoHa:
    """The household mount's to-do lists: ONLY the lists household.yaml names, by reference.

    Two of its three requests WRITE, as service calls, so this is where a wider door would open.
    It has none: a caller says WHICH configured list, the item text and, to complete, an item
    this facade read. The entity is found by reference on the mirror and must be a to-do list;
    domain, service and the status `completed` are literals of the codec. It never touches the
    frozen service table or the executor. Every call raises the three errors of `HaLink.ask`,
    `HouseNotSyncedError`, and `HouseUnavailableError` for a reference that resolves to no list, or
    to one that is `unavailable`, on which Home Assistant would do nothing and answer success.
    """

    def __init__(
        self,
        link: HaLink,
        house: HouseView,
        lists: Collection[EntityRef],
        *,
        read_timeout_s: float = 6.0,
        write_timeout_s: float = 10.0,
    ) -> None:
        self._link = link
        self._house = house
        self._lists = frozenset(lists)
        self._read_timeout_s = read_timeout_s
        self._write_timeout_s = write_timeout_s

    def check(self, todo_list: EntityRef) -> None:
        """Raise what a write to this list would raise before anything is sent, and send nothing."""
        self._entity_id(todo_list)

    async def open_items(self, todo_list: EntityRef) -> tuple[TodoItem, ...]:
        """Return the list's open items, each reduced to a clean summary and its uid."""
        request = GetTodoItems(self._entity_id(todo_list))
        return await self._link.ask(request, timeout_s=self._read_timeout_s)

    async def add(self, todo_list: EntityRef, summary: str) -> None:
        """Add one item; `AddTodoItem` refuses a summary that is not one clean line."""
        request = AddTodoItem(self._entity_id(todo_list), summary)
        await self._link.ask(request, timeout_s=self._write_timeout_s)

    async def complete(self, todo_list: EntityRef, item: TodoItem) -> None:
        """Mark an item `open_items` returned as completed, by its uid where it has one."""
        request = CompleteTodoItem(self._entity_id(todo_list), item.uid or item.summary)
        await self._link.ask(request, timeout_s=self._write_timeout_s)

    def _entity_id(self, todo_list: EntityRef) -> EntityId:
        if todo_list not in self._lists:
            raise InvalidValueError("not a to-do list household.yaml names")
        snapshot = self._house.snapshot()
        found = snapshot.by_ref(todo_list)
        if found is None or found.domain != TODO_DOMAIN:
            raise HouseUnavailableError("the reference names no one to-do list")
        return reachable(found.entity_id, snapshot)


class PhoneHa:
    """The household's phones: a push to a phone household.yaml names, and to nothing else.

    It sends a service call, so this is where a wider door would open. It has none: a caller says
    WHICH phone, by the notify action household.yaml names for it, and hands over a push the
    domain built, whose one link the server wrote; the domain `notify` is a literal of the codec.
    It never touches the frozen service table or the executor. `send` raises the three errors of
    `HaLink.ask`; Home Assistant answers an action it does not have with `not_found`.
    """

    def __init__(
        self, link: HaLink, actions: Collection[str], *, write_timeout_s: float = 10.0
    ) -> None:
        self._link = link
        self._actions = frozenset(actions)
        self._write_timeout_s = write_timeout_s

    def check(self) -> None:
        """Raise `HouseUnavailableError` while there is no connection that could carry a push."""
        if self._link.connection_id is None:
            raise HouseUnavailableError("there is no connection to Home Assistant")

    async def send(self, action: str, push: PhonePush) -> None:
        """Put `push` on the phone behind `action`; `NotifyPhone` refuses one too big to send."""
        if action not in self._actions:
            raise InvalidValueError("not a phone household.yaml names")
        await self._link.ask(NotifyPhone(action, push), timeout_s=self._write_timeout_s)


class WeatherHa:
    """`WeatherReader`: the forecast of the ONE weather entity policy.yaml names.

    A read that Home Assistant takes as a service call, so this is where a wider door would
    open. It has none: the only argument is the KIND of forecast, the entity is found by the
    policy's reference on the mirror, and the one request it builds can name a weather entity
    and nothing else. It never touches the frozen service table or the executor.
    """

    def __init__(
        self, link: HaLink, house: HouseView, entity: EntityRef, *, read_timeout_s: float = 10.0
    ) -> None:
        self._link = link
        self._house = house
        self._entity = entity
        self._read_timeout_s = read_timeout_s

    async def forecast(self, kind: ForecastKind) -> tuple[ForecastEntry, ...]:
        """Return the configured entity's forecast, reduced to typed entries by the decoder."""
        found = self._house.snapshot().by_ref(self._entity)
        if found is None or found.domain != self._entity.domain:
            raise HouseUnavailableError("the weather reference names no one weather entity")
        request = GetWeatherForecast(found.entity_id, kind)
        return await self._link.ask(request, timeout_s=self._read_timeout_s)


class LocationHa:
    """`LocationReader`: where the house is, from Home Assistant's own core configuration.

    It can build ONE request, `FetchLocation`, which takes nothing from anybody: no argument, no
    entity, no domain, no service. The decoder keeps the location and drops the rest of the
    configuration where the reply is read, so this facade has nothing else to hand over.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 5.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    async def location(self) -> HouseLocation:
        """Return the house's location as Home Assistant's configuration has it, unrounded."""
        return await self._link.ask(FetchLocation(), timeout_s=self._read_timeout_s)


class WitnessHa:
    """`WitnessFeed`: state changes with their reported origin, plus one live state read.

    The read budget is short because a person stands at the button while the deadline runs.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 3.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Forward every state change to `listener`; return how to stop. It survives reconnects.

        The listener runs inside the connection's receive path: it must be quick and must not raise.
        """

        def forward_state_changes(event: HouseEvent) -> None:
            if isinstance(event, StateChanged):
                listener(event)

        return self._link.listen(forward_state_changes)

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask Home Assistant, not the mirror, for one entity's state now; None if it has none."""
        return await self._link.ask(FetchState(entity_id), timeout_s=self._read_timeout_s)
