"""The connection to the in-memory house: a HaLink with real failures, and unchecked role ports."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from typing import Any, cast

from haso_house.domain import (
    AddTodoItem,
    CallService,
    CompleteTodoItem,
    EntityId,
    EntityState,
    FetchHistory,
    FetchLocation,
    FetchLogbook,
    FetchNotifyActions,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    ForecastEntry,
    GetCalendarEvents,
    GetTodoItems,
    GetWeatherForecast,
    HaConnectionId,
    HaRequest,
    HouseEvent,
    HouseLocation,
    InvalidValueError,
    LinkDown,
    LinkDownReason,
    LinkUp,
    LogbookEntry,
    NotifyPhone,
    NumericSummary,
    RecogniseSentence,
    Recognition,
    RecorderWindow,
    RegistryChanged,
    ServiceCall,
    StartSpeechScript,
    StateChanged,
    StateSample,
    SystemLogEntry,
    open_todo_items,
    typed_forecast,
)
from haso_house.ports import (
    Clock,
    HaLink,
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseEventListener,
    HouseUnavailableError,
    Unsubscribe,
    wait_at_most,
)
from haso_house.testing.fake_house import FakeHouse

type _RequestType = type[HaRequest[Any]]


class FakeHaLink:
    """The test double for the `HaLink` port. Starts connected unless told otherwise.

    Attributes:
        house: The in-memory house behind the link. Change it to make things happen.
        asked: Every request that reached the link, in order, including failed ones.
        timeouts: The `timeout_s` each of those requests was given, in the same order.
    """

    def __init__(self, house: FakeHouse, clock: Clock, *, connected: bool = True) -> None:
        self.house = house
        self.asked: list[HaRequest[Any]] = []
        self.timeouts: list[float] = []
        self._clock = clock
        self._connections = 0
        self._connection_id: HaConnectionId | None = None
        self._listeners: list[HouseEventListener] = []
        self._failures: dict[_RequestType, list[Exception]] = {}
        self._held: set[_RequestType] = set()
        self._late: dict[_RequestType, float] = {}
        self._waiting: list[tuple[_RequestType, asyncio.Future[None]]] = []
        self._answers: dict[_RequestType, Callable[[Any], object]] = {
            CallService: self._call_service,
            FetchRegistries: lambda _: house.registries(),
            FetchStates: lambda _: house.states(),
            FetchState: lambda request: house.state_of(request.entity_id),
            FetchHistory: lambda request: house.recorder.history(request.window),
            FetchStatistics: lambda request: house.recorder.statistics(request.window),
            FetchLogbook: lambda request: house.recorder.logbook(request.window),
            FetchSystemLog: lambda _: house.recorder.system_log(),
            FetchLocation: self._location,
            FetchNotifyActions: lambda _: frozenset(house.phones),
            RecogniseSentence: lambda request: house.recognise(request.text, request.device_id),
            GetCalendarEvents: lambda request: tuple(house.calendars.get(request.entity_id, ())),
            GetWeatherForecast: self._forecast,
            GetTodoItems: lambda request: open_todo_items(house.todo_lists[request.entity_id]),
            AddTodoItem: lambda request: house.add_todo_item(request.entity_id, request.summary),
            CompleteTodoItem: lambda request: house.complete_todo_item(
                request.entity_id, request.item
            ),
            NotifyPhone: lambda request: house.notify(request.action, request.push),
            StartSpeechScript: lambda request: house.start_script(
                request.entity_id, request.variables
            ),
        }
        house.subscribe(self._forward)
        if connected:
            self._open()

    @property
    def connection_id(self) -> HaConnectionId | None:
        """The current connection id, or None while disconnected."""
        return self._connection_id

    @property
    def service_calls(self) -> tuple[ServiceCall, ...]:
        """Every service call the house actually carried out, in order."""
        return tuple(self.house.service_calls)

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        """Answer from the house, after applying whatever failure the test has injected.

        Raises `HouseUnavailableError` while disconnected, and `HaRequestTimeoutError` when a held
        request is still held, or a late answer is still due, after `timeout_s` virtual seconds.
        """
        self.asked.append(request)
        self.timeouts.append(timeout_s)
        kind = type(request)
        if self._connection_id is None:
            raise HouseUnavailableError("the fake link is disconnected")
        if self._failures.get(kind):
            raise self._failures[kind].pop(0)
        if kind in self._held:
            try:
                await wait_at_most(self._clock, self._wait_for_release(kind), timeout_s)
            except TimeoutError as error:
                raise HaRequestTimeoutError("the held request ran out of time") from error
        answer = self._answers[kind]
        try:
            reply = cast("ReplyT", answer(request))
        except KeyError as error:  # a target, a list or an item the house does not have
            raise HaRequestFailedError("not_found") from error
        late_s = self._late.get(kind, 0.0)
        if late_s > 0:  # a slow hub: the house has ALREADY changed, only the reply is late
            with suppress(TimeoutError):  # a connection that drops meanwhile takes it along
                wait_s = min(late_s, timeout_s)
                await wait_at_most(self._clock, self._wait_for_release(kind), wait_s)
            if late_s > timeout_s:
                raise HaRequestTimeoutError("the reply came later than the caller allowed")
        return reply

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        """Register a listener for house events and for `LinkUp` / `LinkDown`."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def fail_next(self, kind: _RequestType, error: Exception, *, times: int = 1) -> None:
        """Make the next `times` requests of this type raise `error` instead of being answered."""
        self._failures.setdefault(kind, []).extend([error] * times)

    def hold(self, kind: _RequestType) -> None:
        """Make requests of this type hang until `release`, a disconnect, or their time limit."""
        self._held.add(kind)

    def answer_late(self, kind: _RequestType, seconds: float) -> None:
        """Carry requests of this type out AT ONCE and reply `seconds` later: a slow cloud hub.

        A caller that allowed less time gets `HaRequestTimeoutError` for something that happened,
        which `hold` cannot show: a held request never reaches the house. So does one whose
        connection drops meanwhile, with `HouseUnavailableError`. 0 answers at once again.
        """
        self._late[kind] = seconds

    def release(self, kind: _RequestType) -> None:
        """Stop holding this type and let the requests that were hanging be answered."""
        self._held.discard(kind)
        for held_kind, waiter in self._waiting:
            if held_kind is kind and not waiter.done():
                waiter.set_result(None)

    def disconnect(self, reason: LinkDownReason = LinkDownReason.CLOSED_BY_PEER) -> None:
        """Drop the connection: hanging requests fail, listeners get `LinkDown`."""
        self._connection_id = None
        for _, waiter in self._waiting:
            if not waiter.done():
                dropped = "the connection dropped mid-request"
                waiter.set_exception(HouseUnavailableError(dropped, maybe_done=True))
        self._emit(LinkDown(reason, self._clock.now()))

    def reconnect(self) -> HaConnectionId:
        """Come back under a NEW connection id; listeners get `LinkUp`."""
        return self._open()

    def _open(self) -> HaConnectionId:
        self._connections += 1
        self._connection_id = HaConnectionId(f"fake-connection-{self._connections}")
        self._emit(LinkUp(self._connection_id, self._clock.now()))
        return self._connection_id

    async def _wait_for_release(self, kind: _RequestType) -> None:
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (kind, waiter)
        self._waiting.append(entry)
        try:
            await waiter
        finally:
            self._waiting.remove(entry)

    def _forecast(self, request: GetWeatherForecast) -> tuple[ForecastEntry, ...]:
        """The provider's RAW rows through the domain's own reduction, as the real decoder does."""
        rows = self.house.forecasts.get(request.entity_id, {}).get(request.forecast, [])
        return typed_forecast(rows, request.forecast)

    def _location(self, _: FetchLocation) -> HouseLocation:
        """The house's RAW configuration through the domain's own reduction, as the decoder does.

        A configuration with no usable coordinates fails as it does on the real link.
        """
        try:
            return HouseLocation.of(self.house.core_config)
        except InvalidValueError as error:
            raise HaRequestFailedError("undecodable_reply") from error

    def _call_service(self, request: CallService) -> None:
        self.house.carry_out(request.call)

    def _forward(self, event: StateChanged | RegistryChanged) -> None:
        if self._connection_id is not None:
            self._emit(event)

    def _emit(self, event: HouseEvent) -> None:
        for listener in list(self._listeners):
            listener(event)


class UncheckedHa:
    """Every role port passed straight through to one `HaLink`, with NO policy re-check.

    Implements `ServiceCaller`, `SentenceRecogniser`, `RecorderReader`, `DiagnosticsReader` and
    `WitnessFeed`; every request gets the same `timeout_s`.
    """

    def __init__(self, link: HaLink, *, timeout_s: float = 5.0) -> None:
        self._link = link
        self._timeout_s = timeout_s

    async def call_service(self, call: ServiceCall) -> None:
        """Send the call as it is. No NEVER re-check happens here."""
        await self._link.ask(CallService(call), timeout_s=self._timeout_s)

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Ask the link what the sentence would do."""
        request = RecogniseSentence(text, language, device_id)
        return await self._link.ask(request, timeout_s=self._timeout_s)

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Read state history through the link."""
        return await self._link.ask(FetchHistory(window), timeout_s=self._timeout_s)

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Read numeric statistics through the link."""
        return await self._link.ask(FetchStatistics(window), timeout_s=self._timeout_s)

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Read logbook lines through the link."""
        return await self._link.ask(FetchLogbook(window), timeout_s=self._timeout_s)

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Read the system log through the link."""
        return await self._link.ask(FetchSystemLog(), timeout_s=self._timeout_s)

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Forward the link's state changes, and nothing else, to `listener`."""

        def only_state_changes(event: HouseEvent) -> None:
            if isinstance(event, StateChanged):
                listener(event)

        return self._link.listen(only_state_changes)

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask the link for one entity's state right now."""
        return await self._link.ask(FetchState(entity_id), timeout_s=self._timeout_s)
