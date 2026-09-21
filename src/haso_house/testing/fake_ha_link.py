"""A `HaLink` over the in-memory house, with the failures a real connection has.

It answers the typed requests from a `FakeHouse`, forwards the house's events while "connected",
and lets a test inject what a network does: an error reply, a request that never returns, a
connection that drops mid-call and comes back under a new id.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

from haso_house.clock import wait_at_most
from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchLogbook,
    FetchRegistries,
    FetchState,
    FetchStates,
    FetchStatistics,
    FetchSystemLog,
    HaRequest,
    RecogniseSentence,
)
from haso_house.domain.house_events import (
    HouseEvent,
    LinkDown,
    LinkDownReason,
    LinkUp,
    RegistryChanged,
    StateChanged,
)
from haso_house.domain.ids import HaConnectionId
from haso_house.domain.services import ServiceCall
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseEventListener,
    HouseUnavailableError,
    Unsubscribe,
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
            RecogniseSentence: lambda request: house.recognise(request.text, request.device_id),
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

        A held request waits on the fake clock and raises `HaRequestTimeoutError` once
        `timeout_s` virtual seconds have passed, as the real link does.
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
        return cast("ReplyT", self._answers[kind](request))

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
        """Make requests of this type hang until `release`, a disconnect, or their time limit.

        This is how a test produces a timeout: hold, start the call, advance the fake clock.
        """
        self._held.add(kind)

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
                waiter.set_exception(HouseUnavailableError("the connection dropped mid-request"))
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

    def _call_service(self, request: CallService) -> None:
        try:
            self.house.carry_out(request.call)
        except KeyError as error:
            raise HaRequestFailedError("not_found") from error

    def _forward(self, event: StateChanged | RegistryChanged) -> None:
        if self._connection_id is not None:
            self._emit(event)

    def _emit(self, event: HouseEvent) -> None:
        for listener in list(self._listeners):
            listener(event)
