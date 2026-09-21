"""The one connection to Home Assistant, behind the `HaLink` port.

`WsHaLink.run` keeps one authenticated connection alive: connect, authenticate, subscribe, serve,
then wait (bounded, doubling, on the injected clock) and start again under a new connection id.
`ask` sends a typed request and waits for its replies for as long as its CALLER allows and no
longer. Listeners hear state and registry changes, and `LinkDown` then `LinkUp` around every gap.
`Conversation` is what one connection asks of its user: numbered frames, replies paired by number.

The Home Assistant credential lives in `LinkSettings` and goes into exactly one frame. It is in no
repr, no log field and no exception message. What a frame looks like is the business of
`haso_house.ha.commands`; this module holds no Home Assistant command string.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any, Literal

from haso_house.clock import wait_at_most
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import HaRequest
from haso_house.domain.house_events import HouseEvent, LinkDown, LinkDownReason, LinkUp
from haso_house.domain.ids import HaConnectionId
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.ha.commands import auth, errors
from haso_house.ha.commands.events import decode_event, subscription_frames
from haso_house.ha.commands.frames import ErrorFrame, ResultFrame, numbered, read_reply
from haso_house.ha.commands.replies import decode
from haso_house.ha.commands.requests import encode, follow_up
from haso_house.ha.transport import PeerClosedError, TransportError, WsConnection, WsTransport
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseError,
    HouseEventListener,
    HouseUnavailableError,
    Unsubscribe,
)
from haso_house.ports.ids import IdSource
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_labels import RequestResult
from haso_house.ports.telemetry_metrics import MetricName

AUTH_RETRY_MAX_S = 3600.0
"""The longest wait after a REFUSED credential; that wait starts at `backoff_max_s` and doubles.

The credential is fixed for the life of the process, and every retry is a failed login that Home
Assistant forgets only after a good one. Trying rarely keeps them few; it cannot rule out a ban.
"""


@dataclass(frozen=True)
class LinkSettings:
    """How to reach Home Assistant, and how patiently.

    Attributes:
        mode: `standalone` (the `url` given, with a long-lived token) or `supervisor` (the
            Supervisor's Core proxy, with the Supervisor token). The exchange is the same.
        url: Home Assistant's WebSocket address. Ignored in `supervisor` mode.
        token: The credential. Never shown by `repr`, never logged, never in an error.
        connect_timeout_s: Most time one step of bringing a connection up, or closing it, takes.
        backoff_min_s: The wait before the first retry; it doubles with every failure in a row.
        backoff_max_s: The longest wait, except after a refused credential (`AUTH_RETRY_MAX_S`).

    Raises:
        InvalidValueError: No token, no address in `standalone` mode, or unusable times.
    """

    mode: Literal["standalone", "supervisor"]
    url: str
    token: str = field(repr=False)
    connect_timeout_s: float = 10.0
    backoff_min_s: float = 1.0
    backoff_max_s: float = 60.0

    def __post_init__(self) -> None:
        if not self.token:
            raise InvalidValueError("the link needs a Home Assistant credential")
        if not self.endpoint:
            raise InvalidValueError("standalone mode needs the address of Home Assistant")
        if self.connect_timeout_s <= 0 or not 0 < self.backoff_min_s <= self.backoff_max_s:
            raise InvalidValueError("timeouts must be positive and backoff_min_s <= backoff_max_s")

    @property
    def endpoint(self) -> str:
        """The address the link connects to: the Supervisor's proxy, or the configured `url`."""
        return auth.SUPERVISOR_CORE_WEBSOCKET if self.mode == "supervisor" else self.url


class _AuthRejectedError(HouseError):
    """Home Assistant refused the credential. Carries nothing of what Home Assistant said."""


@contextmanager
def _observed(telemetry: Telemetry, clock: Clock, request: HaRequest[Any]) -> Generator[None]:
    """Report one request (span, counter, duration) however it ends, except by cancellation."""
    kind, started = request.kind, clock.monotonic()
    result: RequestResult | None = None
    with telemetry.span(SpanName.HA_REQUEST, request=kind) as span:
        try:
            yield
            result = RequestResult.OK
        except HaRequestFailedError as error:
            result = RequestResult.FAILED
            telemetry.event(LogEvent.HA_REQUEST_FAILED, request=kind, error_code=error.code)
            raise
        except HaRequestTimeoutError:
            result = RequestResult.TIMED_OUT
            raise
        except HouseUnavailableError:
            result = RequestResult.UNAVAILABLE
            raise
        finally:
            if result is not None:
                span.set(result=result)
                telemetry.count(MetricName.HA_REQUESTS, request=kind, result=result)
                elapsed = clock.monotonic() - started
                telemetry.observe(MetricName.HA_REQUEST_DURATION, elapsed, request=kind)


class Conversation:
    """One authenticated connection in use: numbers frames, keeps their order, pairs each reply.

    Attributes:
        connection_id: The id the link gave this connection.
    """

    def __init__(self, connection: WsConnection, connection_id: HaConnectionId) -> None:
        self.connection_id = connection_id
        self._connection = connection
        self._last_id = 0
        self._sending = asyncio.Lock()
        self._askers: dict[int, asyncio.Future[JsonValue]] = {}
        self._over = False

    @property
    def in_flight(self) -> int:
        """How many frames are waiting for their reply."""
        return len(self._askers)

    async def exchange(self, frames: Sequence[JsonObject]) -> list[JsonValue]:
        """Send `frames` and return their results in the same order. The caller bounds the wait.

        Raises:
            HouseUnavailableError: The connection is over, or ended before every reply came.
            HaRequestFailedError: Home Assistant answered one of the frames with an error.
        """
        if self._over:
            raise HouseUnavailableError("the connection to Home Assistant has ended")
        mine: dict[int, asyncio.Future[JsonValue]] = {}
        try:
            # Home Assistant refuses an id that is not higher than the last one it saw, so an id
            # is taken and its frame sent under one lock: concurrent askers cannot overtake.
            async with self._sending:
                for frame in frames:
                    self._last_id += 1
                    asker: asyncio.Future[JsonValue] = asyncio.get_running_loop().create_future()
                    mine[self._last_id] = self._askers[self._last_id] = asker
                    await self._connection.send(numbered(frame, self._last_id))
            return list(await asyncio.gather(*mine.values()))
        except TransportError as error:
            raise HouseUnavailableError("the connection failed while sending") from error
        finally:
            for message_id, asker in mine.items():
                self._askers.pop(message_id, None)  # a reply that comes too late finds nobody
                asker.cancel()  # also marks a failure nobody awaited as seen: quiet logs

    async def receive_until_over(self, on_other: Callable[[JsonObject], None]) -> None:
        """Pair replies with their askers and hand every other frame to `on_other`, to the end.

        Never returns normally. However it ends, cancellation included, every request still in
        flight fails with `HouseUnavailableError` and no further exchange is accepted.

        Raises:
            PeerClosedError: The peer closed the connection.
            TransportError: The connection failed.
        """
        try:
            while True:
                frame = await self._connection.receive()
                reply = read_reply(frame)
                if reply is None:
                    on_other(frame)
                else:
                    self._settle(reply)
        finally:
            self._over = True
            for asker in self._askers.values():
                if not asker.done():
                    asker.set_exception(HouseUnavailableError("the connection dropped mid-request"))

    def _settle(self, reply: ResultFrame | ErrorFrame) -> None:
        asker = self._askers.get(reply.message_id)
        if asker is None or asker.done():
            return
        if isinstance(reply, ErrorFrame):
            asker.set_exception(HaRequestFailedError(reply.code))
        else:
            asker.set_result(reply.result)


class WsHaLink:
    """The `HaLink` over a `WsTransport`. One instance per process; `run` it until shutdown."""

    def __init__(
        self,
        settings: LinkSettings,
        transport: WsTransport,
        clock: Clock,
        ids: IdSource,
        telemetry: Telemetry,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._clock = clock
        self._ids = ids
        self._telemetry = telemetry
        self._listeners: list[HouseEventListener] = []
        self._live: Conversation | None = None
        self._attempt = 0  # attempts since the link was last up
        self._delay = settings.backoff_min_s  # the wait after the next failure

    @property
    def connection_id(self) -> HaConnectionId | None:
        """The connection that is serving requests, or None while there is none."""
        return None if self._live is None else self._live.connection_id

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        """Send `request` and return its typed reply, waiting at most `timeout_s` on the clock.

        Raises:
            HouseUnavailableError: Not connected (raised at once), or the connection dropped.
            HaRequestFailedError: Home Assistant refused, or the codec did, with the short code
                `codec_refused_request` or `undecodable_reply`: callers meet three errors only.
            HaRequestTimeoutError: No reply within `timeout_s`.
        """
        live = self._live
        # The caller's task never saw the connection being made, so its id is bound here too.
        context = {} if live is None else {"ha_connection_id": live.connection_id}
        with self._telemetry.bound(**context), _observed(self._telemetry, self._clock, request):
            if live is None:
                raise HouseUnavailableError("there is no connection to Home Assistant")
            try:
                return await wait_at_most(self._clock, self._answer(live, request), timeout_s)
            except TimeoutError as error:
                self._telemetry.event(
                    LogEvent.HA_REQUEST_TIMED_OUT, request=request.kind, timeout_s=timeout_s
                )
                raise HaRequestTimeoutError(f"no reply within {timeout_s} s") from error

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        """Register `listener` for every house event from now on; it survives reconnects."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    async def run(self) -> None:
        """Keep one connection alive until cancelled; cancelling closes it and fails askers."""
        self._telemetry.gauge(MetricName.HA_LINK_UP, 0)
        while True:
            self._attempt += 1
            try:
                reason = await self._one_connection()
            except asyncio.CancelledError:
                down = LinkDownReason.SHUTDOWN
                self._telemetry.event(LogEvent.HA_LINK_DOWN, cause=down, retry_in_s=None)
                raise
            low, high = self._settings.backoff_min_s, self._settings.backoff_max_s
            if reason is LinkDownReason.AUTH_REJECTED:
                low, high = high, max(high, AUTH_RETRY_MAX_S)
            wait = min(max(self._delay, low), high)
            self._telemetry.event(LogEvent.HA_LINK_DOWN, cause=reason, retry_in_s=wait)
            self._telemetry.count(MetricName.HA_RECONNECTS, cause=reason)
            await self._clock.sleep(wait)
            self._delay = wait * 2  # every failure in a row doubles it; coming up starts it over

    async def _one_connection(self) -> LinkDownReason:
        """Connect, authenticate and serve until the connection ends; leave the link marked down."""
        reason = LinkDownReason.SHUTDOWN  # what a cancellation leaves behind
        connection: WsConnection | None = None
        mode = self._settings.mode
        self._telemetry.event(LogEvent.HA_LINK_CONNECTING, mode=mode, attempt=self._attempt)
        try:
            connection = await self._promptly(self._transport.connect(self._settings.endpoint))
            version = await self._promptly(self._authenticate(connection))
            await self._serve(connection, version)
        except TimeoutError:
            reason = LinkDownReason.TIMEOUT
        except _AuthRejectedError:
            reason = LinkDownReason.AUTH_REJECTED
            self._telemetry.event(LogEvent.HA_LINK_AUTH_REJECTED, mode=mode)
        except PeerClosedError:
            reason = LinkDownReason.CLOSED_BY_PEER
        except HouseError:
            reason = LinkDownReason.TRANSPORT_ERROR
        finally:
            self._live = None
            self._telemetry.gauge(MetricName.HA_LINK_UP, 0)
            self._tell(LinkDown(reason, self._clock.now()))
            if connection is not None:
                with suppress(TimeoutError):  # a peer that ignores the closing handshake
                    await self._promptly(connection.close())
        return reason

    async def _authenticate(self, connection: WsConnection) -> str | None:
        """Present the credential, but only to a peer that asked for it as Home Assistant does."""
        greeting = await connection.receive()
        if not auth.is_auth_required(greeting):
            raise TransportError("the peer did not open as Home Assistant does")
        await connection.send(auth.auth_frame(self._settings.token))
        verdict = await connection.receive()
        if auth.is_auth_invalid(verdict):
            raise _AuthRejectedError("Home Assistant refused the credential")
        if not auth.is_auth_ok(verdict):
            raise TransportError("the peer answered the credential with something unexpected")
        return auth.ha_version(verdict) or auth.ha_version(greeting)

    async def _serve(self, connection: WsConnection, version: str | None) -> None:
        """Subscribe, announce the link up, and receive until the connection ends (by raising)."""
        live = Conversation(connection, HaConnectionId(self._ids.new_id()))
        with self._telemetry.bound(ha_connection_id=live.connection_id):
            receiver = asyncio.ensure_future(live.receive_until_over(self._on_frame))
            try:
                await self._promptly(live.exchange(subscription_frames()))
                self._live = live
                self._telemetry.gauge(MetricName.HA_LINK_UP, 1)
                self._telemetry.event(
                    LogEvent.HA_LINK_UP, attempt=self._attempt, ha_version=version
                )
                self._tell(LinkUp(live.connection_id, self._clock.now()))
                self._attempt, self._delay = 0, self._settings.backoff_min_s  # back-off starts over
                await receiver
            finally:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)

    async def _answer[ReplyT](self, live: Conversation, request: HaRequest[ReplyT]) -> ReplyT:
        try:
            results = await live.exchange(encode(request))
            more = follow_up(request, results)
            if more:  # only then: a reply in hand must not be lost to a connection that ends now
                results += await live.exchange(more)
            return decode(request, results)
        except errors.HaEncodeError as error:
            raise HaRequestFailedError(errors.CODEC_REFUSED_REQUEST) from error
        except errors.HaDecodeError as error:
            raise HaRequestFailedError(errors.UNDECODABLE_REPLY) from error

    async def _promptly[ResultT](self, work: Awaitable[ResultT]) -> ResultT:
        """Await one step of bringing a connection up or down, for at most `connect_timeout_s`."""
        return await wait_at_most(self._clock, work, self._settings.connect_timeout_s)

    def _on_frame(self, frame: JsonObject) -> None:
        try:
            event = decode_event(frame)
        except Exception as error:  # third-party data: whatever it breaks must not end the loop
            self._telemetry.event(LogEvent.HA_EVENT_DROPPED, error_type=type(error).__name__)
            return
        if event is not None:
            self._tell(event)

    def _tell(self, event: HouseEvent) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception as error:  # it promised not to; it must not end the connection
                self._telemetry.event(LogEvent.HA_EVENT_DROPPED, error_type=type(error).__name__)
