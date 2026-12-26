"""The pre-authentication gate: what every HTTP request passes before any SDK code sees it.

It refuses proxy headers, foreign hosts, any method but POST on a mount and oversized bodies, and
backs off peers that keep failing authentication, but only their requests without a valid key:
clients on one machine share `127.0.0.1`, so one revoked node must not lock the others out.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Protocol

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from haso_house.domain import InvalidValueError, KeyCheck, Mount
from haso_house.ports import (
    AuthFailure,
    Clock,
    GateRule,
    LogEvent,
    MetricName,
    SpanName,
    StatusClass,
    Telemetry,
)

FORBIDDEN_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for")
"""Headers only a proxy or a tunnel adds. A request that carries one is refused outright: a person's
device comes through a node on this machine, never through one of those."""

_MOUNT_ROOTS = tuple((f"/{mount.value}", mount) for mount in Mount)  # as asgi.py mounts them
_STATUS_CLASSES = {int(member.value[0]): member for member in StatusClass}  # 2: "2xx" .. 5: "5xx"
_BEARER = "bearer "
_ANY_PORT = ":*"
_LENGTH_DIGITS = 12  # a Content-Length with more digits than this is over any cap
_MAX_TRACKED_PEERS = 1024
_WEBSOCKET_POLICY_VIOLATION = 1008


@dataclass(frozen=True, slots=True)
class GateSettings:
    """What the gate enforces.

    In `allowed_hosts`, `name:*` is that name with any port or none. A peer's first back-off
    comes after `backoff_after` 401 answers and lasts `backoff_base_s`; each later one doubles,
    up to `backoff_max_s`, which is also how long a peer must stay quiet to be forgotten.
    """

    allowed_hosts: tuple[str, ...]
    max_body_bytes: int = 65536
    backoff_after: int = 5
    backoff_base_s: float = 1.0
    backoff_max_s: float = 300.0

    def __post_init__(self) -> None:
        """Refuse, with `InvalidValueError`, values that would silently switch a rule off."""
        if self.max_body_bytes < 0 or self.backoff_after < 1:
            raise InvalidValueError("max_body_bytes must be >= 0 and backoff_after >= 1")
        if not 0 < self.backoff_base_s <= self.backoff_max_s < math.inf:  # false for a NaN too
            raise InvalidValueError("need 0 < backoff_base_s <= backoff_max_s, both finite")


class ResponseJournal(Protocol):
    """What the gate needs of `AuthJournal`, which the layer contract keeps it from importing."""

    async def observe(
        self, mount: Mount | None, status: int, presented: bool, check: KeyCheck | None
    ) -> AuthFailure | None:
        """Take note of one answer the application gave; say which auth failure it was, if one.

        Never raises.
        """
        ...


@dataclass(frozen=True, slots=True)
class _Refusal:
    """One way the gate turns a request away. `reason` is fixed text: nothing a client sent."""

    rule: GateRule
    status: HTTPStatus
    reason: str
    retry_after_s: int | None = None
    allow: str | None = None


_PROXIED = _Refusal(GateRule.PROXY_HEADER, HTTPStatus.FORBIDDEN, "proxied requests are refused")
_WRONG_HOST = _Refusal(GateRule.HOST_MISMATCH, HTTPStatus.MISDIRECTED_REQUEST, "host not served")
_ONLY_POST = _Refusal(
    GateRule.METHOD, HTTPStatus.METHOD_NOT_ALLOWED, "every call is a POST", allow="POST"
)
"""The SDK would answer a GET on a mount with an event stream that nothing here writes to, that no
limit counts, and that stays open when its key is taken away."""
_TOO_LARGE = _Refusal(
    GateRule.BODY_TOO_LARGE, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large"
)


@dataclass(frozen=True, slots=True)
class _RequestFacts:
    """What the gate reads from a request's scope, and nothing else. Lives for one request."""

    mount: Mount | None
    method: str
    peer: str
    proxied: bool
    hosts: tuple[str, ...]
    content_lengths: tuple[str, ...]
    bearer_key: str | None = field(repr=False)

    @classmethod
    def of(cls, scope: Scope) -> _RequestFacts:
        """Read the facts. Header names are lower-cased here, whatever the server did."""
        headers: dict[str, list[str]] = {}
        for raw_name, raw_value in scope.get("headers", ()):
            name = bytes(raw_name).decode("latin-1").lower()
            headers.setdefault(name, []).append(bytes(raw_value).decode("latin-1"))
        path, client = str(scope.get("path", "")), scope.get("client")
        mounts = (m for root, m in _MOUNT_ROOTS if path == root or path.startswith(f"{root}/"))
        # Read as the SDK's bearer backend reads it: first header, any-case scheme, the rest
        # untouched. A scheme with nothing after it is no key at all.
        credentials = headers.get("authorization", [""])[0]
        has_key = credentials.lower().startswith(_BEARER)
        return cls(
            mount=next(mounts, None),
            method=str(scope.get("method", "")),
            peer=str(client[0]) if client else "",
            proxied=any(name in headers for name in FORBIDDEN_HEADERS),
            hosts=tuple(host.lower() for host in headers.get("host", ())),
            content_lengths=tuple(headers.get("content-length", ())),
            bearer_key=(credentials[len(_BEARER) :] or None) if has_key else None,
        )


@dataclass(slots=True)
class _PeerFailures:
    """The 401 answers one peer address has had. `quiet_since` may lie ahead: a block's end."""

    failures: int = 0
    delay_s: float = 0.0
    blocked_until: float = 0.0
    quiet_since: float = 0.0


class _PeerBackoff:
    """Per peer address: how many 401 answers it got, and until when it is backed off.

    A peer is forgotten once quiet for `backoff_max_s` after its last block ended. The table is
    bounded: a new peer that finds it full replaces the longest-quiet one.
    """

    def __init__(self, settings: GateSettings) -> None:
        self._settings = settings
        self._peers: dict[str, _PeerFailures] = {}

    def seconds_left(self, peer: str, now: float) -> float:
        """Return how long `peer` is still backed off; 0.0 when it is not."""
        record = self._peers.get(peer)
        return 0.0 if record is None else max(0.0, record.blocked_until - now)

    def unauthorised(self, peer: str, now: float) -> float:
        """Count one 401 answer; return the seconds of back-off it starts, 0.0 for none.

        An answer that arrives during a back-off neither extends nor doubles it.
        """
        self._make_room_for(peer, now)
        record = self._peers.setdefault(peer, _PeerFailures())
        if now < record.blocked_until:
            return 0.0
        record.failures += 1
        record.quiet_since = now
        if record.failures < self._settings.backoff_after:
            return 0.0
        doubled = record.delay_s * 2 if record.delay_s else self._settings.backoff_base_s
        record.delay_s = min(doubled, self._settings.backoff_max_s)
        record.blocked_until = record.quiet_since = now + record.delay_s
        return record.delay_s

    def _make_room_for(self, peer: str, now: float) -> None:
        """Forget the peers that stayed quiet long enough, and one more if `peer` needs a place."""
        horizon = now - self._settings.backoff_max_s
        for quiet in [p for p, record in self._peers.items() if record.quiet_since <= horizon]:
            del self._peers[quiet]
        if peer not in self._peers and len(self._peers) >= _MAX_TRACKED_PEERS:
            del self._peers[min(self._peers, key=lambda p: self._peers[p].quiet_since)]


class _Exchange:
    """One request on its way through the gate: a capped body in, a watched response out.

    Over the cap, the app is told the client went away, its answer is dropped and `cut_off`
    tells the gate to answer 413 in its place.
    """

    def __init__(self, receive: Receive, send: Send, body_limit: int) -> None:
        self._receive = receive
        self._send = send
        self._body_left = body_limit
        self._body_over = False
        self.status: int | None = None

    @property
    def cut_off(self) -> bool:
        """Whether the body went over the cap before the app had started to answer."""
        return self._body_over and self.status is None

    async def receive(self) -> Message:
        """Hand the app the next piece of the request, as long as the body stays under the cap."""
        if self._body_over:
            return {"type": "http.disconnect"}
        message = await self._receive()
        if message["type"] == "http.request":
            self._body_left -= len(message.get("body", b""))
            if self._body_left < 0:
                self._body_over = True
                return {"type": "http.disconnect"}
        return message

    async def send(self, message: Message) -> None:
        """Forward the app's response and remember its status."""
        if self.cut_off:
            return
        if message["type"] == "http.response.start":
            self.status = int(message["status"])
        await self._send(message)

    async def refuse(self, refusal: _Refusal) -> None:
        """Send the gate's own answer: a status and one fixed line of text."""
        body = f"{refusal.reason}\n".encode()
        headers = [(b"content-type", b"text/plain"), (b"content-length", b"%d" % len(body))]
        if refusal.retry_after_s is not None:
            headers.append((b"retry-after", b"%d" % refusal.retry_after_s))
        if refusal.allow is not None:
            headers.append((b"allow", refusal.allow.encode()))
        self.status = int(refusal.status)
        await self._send({"type": "http.response.start", "status": self.status, "headers": headers})
        await self._send({"type": "http.response.body", "body": body})


class PreAuthGate:
    """The outermost ASGI layer: cheap refusals first, then the app, then the accounting.

    `check_key` is `ClientDirectory.authenticate`, called at most once per request; its result
    goes to the journal, never into a log line.
    """

    def __init__(
        self,
        app: ASGIApp,
        settings: GateSettings,
        check_key: Callable[[str], KeyCheck],
        journal: ResponseJournal,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._app = app
        self._settings = settings
        self._check_key = check_key
        self._journal = journal
        self._clock = clock
        self._telemetry = telemetry
        hosts = [host.lower() for host in settings.allowed_hosts]
        self._exact_hosts = frozenset(h for h in hosts if not h.endswith(_ANY_PORT))
        self._any_port = frozenset(
            h.removesuffix(_ANY_PORT) for h in hosts if h not in self._exact_hosts
        )
        self._backoff = _PeerBackoff(settings)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one ASGI connection. Only `lifespan` passes ungated; a WebSocket is closed."""
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        request = _RequestFacts.of(scope)
        if scope["type"] != "http":
            self._report_refusal(request.mount, GateRule.NOT_HTTP)
            await send({"type": "websocket.close", "code": _WEBSOCKET_POLICY_VIOLATION})
            return
        exchange = _Exchange(receive, send, self._settings.max_body_bytes)
        with self._telemetry.span(SpanName.HTTP_REQUEST, mount=request.mount) as span:
            try:
                await self._serve(scope, request, exchange)
            except Exception:
                exchange.status = exchange.status or int(HTTPStatus.INTERNAL_SERVER_ERROR)
                raise
            finally:
                answered = _status_class(exchange.status)
                span.set(status_class=answered)
                self._telemetry.count(
                    MetricName.HTTP_REQUESTS, mount=request.mount, status_class=answered
                )

    async def _serve(self, scope: Scope, request: _RequestFacts, exchange: _Exchange) -> None:
        """Refuse the request, or let the app answer it and account for the answer."""
        refusal = self._broken_rule(request)
        check: KeyCheck | None = None
        if refusal is None and request.bearer_key is not None:
            check = self._check_key(request.bearer_key)
        if refusal is None:
            refusal = self._backing_off(request, check)
        if refusal is None:
            try:
                refusal = await self._let_in(scope, exchange)
            finally:
                # The client has whatever answer the app began, whether the app then returned,
                # crashed or was cancelled: a 401 counts and is journaled all the same.
                if exchange.status is not None:
                    await self._account(request, check, exchange.status)
        if refusal is not None:
            self._report_refusal(request.mount, refusal.rule)
            await exchange.refuse(refusal)

    def _report_refusal(self, mount: Mount | None, rule: GateRule) -> None:
        self._telemetry.event(LogEvent.HTTP_GATE_REFUSED, mount=mount, rule=rule)
        self._telemetry.count(MetricName.GATE_REFUSALS, mount=mount, rule=rule)

    async def _let_in(self, scope: Scope, exchange: _Exchange) -> _Refusal | None:
        """Run the app. Return the refusal that takes its answer's place when its body was cut."""
        try:
            await self._app(scope, exchange.receive, exchange.send)
        except Exception:
            if not exchange.cut_off:
                raise
            # The app failed because its read was cut short; the 413 is the answer.
        return _TOO_LARGE if exchange.cut_off else None

    def _broken_rule(self, request: _RequestFacts) -> _Refusal | None:
        """Apply the rules that need nothing but the request itself, cheapest first."""
        if request.proxied:
            return _PROXIED
        if len(request.hosts) != 1 or not self._host_allowed(request.hosts[0]):
            return _WRONG_HOST
        if request.mount is not None and request.method != "POST":
            return _ONLY_POST
        if not all(_fits(v, self._settings.max_body_bytes) for v in request.content_lengths):
            return _TOO_LARGE
        return None

    def _host_allowed(self, host: str) -> bool:
        """Whether a lower-cased `Host` value is one the server was configured for."""
        name, _, port = host.rpartition(":")
        portless = name if name and port.isascii() and port.isdigit() else host
        return host in self._exact_hosts or portless in self._any_port

    def _backing_off(self, request: _RequestFacts, check: KeyCheck | None) -> _Refusal | None:
        """Turn away a request without a valid key while its peer is backed off.

        A path outside the mounts is never backed off, so a failing node cannot starve `/healthz`.
        """
        if request.mount is None or (check is not None and check.principal is not None):
            return None
        left = self._backoff.seconds_left(request.peer, self._clock.monotonic())
        if left <= 0:
            return None
        wait_s = max(1, math.ceil(left))
        return _Refusal(GateRule.BACKOFF, HTTPStatus.TOO_MANY_REQUESTS, "backing off", wait_s)

    async def _account(self, request: _RequestFacts, check: KeyCheck | None, status: int) -> None:
        """Count a mount's 401 towards the peer's back-off, then hand the answer to the journal.

        Any other 4xx of the app's (a protocol refusal, an unknown path) gets its one log line here:
        the gate's own refusals and a crash before any answer never come this way.
        """
        # Outside the mounts nobody authenticates: never backed off there, so never counted.
        if status == HTTPStatus.UNAUTHORIZED and request.mount is not None:
            started_s = self._backoff.unauthorised(request.peer, self._clock.monotonic())
            if started_s > 0:
                self._telemetry.event(LogEvent.AUTH_BACKOFF, mount=request.mount, seconds=started_s)
        failure = await self._journal.observe(
            request.mount, status, request.bearer_key is not None, check
        )
        if failure is None and HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
            self._telemetry.event(
                LogEvent.HTTP_REQUEST_REJECTED, mount=request.mount, http_status=status
            )


def _fits(content_length: str, limit: int) -> bool:
    """Whether a declared length is under the cap. One the gate cannot read counts as over it."""
    digits = content_length.isascii() and content_length.isdigit()
    return digits and len(content_length) <= _LENGTH_DIGITS and int(content_length) <= limit


def _status_class(status: int | None) -> StatusClass | None:
    """Reduce a status code to its class; None when the request ended without any answer."""
    if status is None:
        return None
    return _STATUS_CLASSES[min(max(status // 100, 2), 5)]  # 1xx counts as 2xx, 6xx and up as 5xx
