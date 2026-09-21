"""The pre-authentication gate: what every HTTP request passes before any SDK code sees it.

`PreAuthGate` is pure ASGI and wraps the whole application. It refuses a request that carries a
proxy header (nothing sits in front of this server, so that is a misconfiguration or a probe),
names a `Host` the server was not configured for, or has a body over the cap, declared or not.
It backs off peers that keep failing authentication, but ONLY their requests without a valid
key: every client of a one-machine deployment shares `127.0.0.1`, so a back-off that also hit
valid keys would let one revoked node lock the house out.

It also observes every answer of the app, however the app ends afterwards: the root
`http.request` span, the request counter, a mount's 401 answers towards the back-off, and the
auth journal, the one place where a 401 or 403 is classified, logged and audited.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Protocol

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from haso_house.domain.client_keys import KeyCheck
from haso_house.domain.entry_points import Mount
from haso_house.domain.errors import InvalidValueError
from haso_house.ports.clock import Clock
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_labels import GateRule, StatusClass
from haso_house.ports.telemetry_metrics import MetricName

FORBIDDEN_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for")
"""Headers only a proxy or a tunnel adds. A request that carries one is refused outright."""

_MOUNT_ROOTS = (("/voice", Mount.VOICE), ("/operator", Mount.OPERATOR), ("/hooks", Mount.HOOKS))
_STATUS_CLASSES = {int(member.value[0]): member for member in StatusClass}  # 2: "2xx" .. 5: "5xx"
_BEARER = "bearer "
_ANY_PORT = ":*"
_LENGTH_DIGITS = 12  # a Content-Length with more digits than this is over any cap
_MAX_TRACKED_PEERS = 1024
_WEBSOCKET_POLICY_VIOLATION = 1008


@dataclass(frozen=True, slots=True)
class GateSettings:
    """What the gate enforces; built by the composition root from the validated settings.

    Attributes:
        allowed_hosts: `Host` values the gate accepts; `name:*` is that name with any port or none.
        max_body_bytes: The largest request body the wrapped app is ever given.
        backoff_after: How many 401 answers a peer gets before its first back-off.
        backoff_base_s: The first back-off; every 401 after a back-off doubles the next one.
        backoff_max_s: The longest back-off, and how long a peer must stay quiet to be forgotten.
    """

    allowed_hosts: tuple[str, ...]
    max_body_bytes: int = 65536
    backoff_after: int = 5
    backoff_base_s: float = 1.0
    backoff_max_s: float = 300.0

    def __post_init__(self) -> None:
        """Refuse values that would switch a rule off without a sound: a back-off of no length."""
        if self.max_body_bytes < 0 or self.backoff_after < 1:
            raise InvalidValueError("max_body_bytes must be >= 0 and backoff_after >= 1")
        if not 0 < self.backoff_base_s <= self.backoff_max_s < math.inf:  # false for a NaN too
            raise InvalidValueError("need 0 < backoff_base_s <= backoff_max_s, both finite")


class ResponseJournal(Protocol):
    """What the gate needs of `haso_mcp.auth_journal.AuthJournal`.

    Declared here because the layer contract keeps the two modules from importing each other;
    the composition root hands the gate the real journal.
    """

    async def observe(
        self, mount: Mount | None, status: int, presented: bool, check: KeyCheck | None
    ) -> object:
        """Take note of one answer the application gave. Never raises."""
        ...


@dataclass(frozen=True, slots=True)
class _Refusal:
    """One way the gate turns a request away. `reason` is fixed text: nothing a client sent."""

    rule: GateRule
    status: HTTPStatus
    reason: str
    retry_after_s: int | None = None


_PROXIED = _Refusal(GateRule.PROXY_HEADER, HTTPStatus.FORBIDDEN, "proxied requests are refused")
_WRONG_HOST = _Refusal(GateRule.HOST_MISMATCH, HTTPStatus.MISDIRECTED_REQUEST, "host not served")
_TOO_LARGE = _Refusal(
    GateRule.BODY_TOO_LARGE, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large"
)


@dataclass(frozen=True, slots=True)
class _RequestFacts:
    """What the gate reads from a request's scope, and nothing else. Lives for one request."""

    mount: Mount | None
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
        # The key is read as the SDK's bearer backend reads it: first header, any-case scheme,
        # the rest untouched. A scheme with nothing after it is no key at all.
        credentials = headers.get("authorization", [""])[0]
        has_key = credentials.lower().startswith(_BEARER)
        return cls(
            mount=next(mounts, None),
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

    A peer is forgotten once it has been quiet for `backoff_max_s` AFTER its last block ended,
    so sitting out one block does not reset the doubling. The table is bounded: a NEW peer that
    finds it full takes the place of the longest-quiet one; a tracked peer displaces nobody.
    """

    def __init__(self, settings: GateSettings) -> None:
        self._settings = settings
        self._peers: dict[str, _PeerFailures] = {}

    def seconds_left(self, peer: str, now: float) -> float:
        """Return how long `peer` is still backed off; 0.0 when it is not."""
        record = self._peers.get(peer)
        return 0.0 if record is None else max(0.0, record.blocked_until - now)

    def unauthorised(self, peer: str, now: float) -> float:
        """Count one 401 answer; return the length of the back-off it starts, 0.0 for none.

        An answer that arrives during a back-off belongs to a request from before it, and
        neither extends nor doubles it.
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

    The app is given `receive` and `send`. When the client sends more than the cap, the app is
    told the client went away (how ASGI says "stop reading"), whatever it then tries to answer
    is dropped, and `cut_off` tells the gate to answer 413 in its place.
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
        self.status = int(refusal.status)
        await self._send({"type": "http.response.start", "status": self.status, "headers": headers})
        await self._send({"type": "http.response.body", "body": body})


class PreAuthGate:
    """The outermost ASGI layer: cheap refusals first, then the app, then the accounting.

    `check_key` is `ClientDirectory.authenticate`. It is called at most once per request; its
    result decides the back-off exemption and goes to the journal, never into a log line.
    """

    def __init__(  # noqa: PLR0917  (six collaborators, passed in as the composition root has them)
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
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": _WEBSOCKET_POLICY_VIOLATION})
            return
        request = _RequestFacts.of(scope)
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
                # The client HAS whatever answer the app began, whether the app then returned,
                # crashed or was cancelled: a 401 counts and is journaled all the same.
                if exchange.status is not None:
                    await self._account(request, check, exchange.status)
        if refusal is not None:
            mount, rule = request.mount, refusal.rule
            self._telemetry.event(LogEvent.HTTP_GATE_REFUSED, mount=mount, rule=rule)
            self._telemetry.count(MetricName.GATE_REFUSALS, mount=mount, rule=rule)
            await exchange.refuse(refusal)

    async def _let_in(self, scope: Scope, exchange: _Exchange) -> _Refusal | None:
        """Run the app. Return the refusal that takes its answer's place when its body was cut."""
        try:
            await self._app(scope, exchange.receive, exchange.send)
        except Exception:
            if not exchange.cut_off:
                raise
            # The app failed BECAUSE its read was cut short; the 413 is the answer.
        return _TOO_LARGE if exchange.cut_off else None

    def _broken_rule(self, request: _RequestFacts) -> _Refusal | None:
        """Apply the rules that need nothing but the request itself, cheapest first."""
        if request.proxied:
            return _PROXIED
        if len(request.hosts) != 1 or not self._host_allowed(request.hosts[0]):
            return _WRONG_HOST
        if not all(_fits(v, self._settings.max_body_bytes) for v in request.content_lengths):
            return _TOO_LARGE
        return None

    def _host_allowed(self, host: str) -> bool:
        """Whether a lower-cased `Host` value is one the server was configured for."""
        name, _, port = host.rpartition(":")
        portless = name if name and port.isascii() and port.isdigit() else host
        return host in self._exact_hosts or portless in self._any_port

    def _backing_off(self, request: _RequestFacts, check: KeyCheck | None) -> _Refusal | None:
        """Turn away a request WITHOUT a valid key while its peer is backed off.

        A path outside the mounts authenticates nobody, so it is never backed off: a failing
        node must not be able to starve the liveness probe either.
        """
        if request.mount is None or (check is not None and check.principal is not None):
            return None
        left = self._backoff.seconds_left(request.peer, self._clock.monotonic())
        if left <= 0:
            return None
        wait_s = max(1, math.ceil(left))
        return _Refusal(GateRule.BACKOFF, HTTPStatus.TOO_MANY_REQUESTS, "backing off", wait_s)

    async def _account(self, request: _RequestFacts, check: KeyCheck | None, status: int) -> None:
        """Count a mount's 401 towards the peer's back-off, then hand the answer to the journal."""
        # Outside the mounts nobody authenticates: never backed off there, so never counted.
        if status == HTTPStatus.UNAUTHORIZED and request.mount is not None:
            started_s = self._backoff.unauthorised(request.peer, self._clock.monotonic())
            if started_s > 0:
                self._telemetry.event(LogEvent.AUTH_BACKOFF, mount=request.mount, seconds=started_s)
        await self._journal.observe(request.mount, status, request.bearer_key is not None, check)


def _fits(content_length: str, limit: int) -> bool:
    """Whether a declared length is under the cap. One the gate cannot read counts as over it."""
    digits = content_length.isascii() and content_length.isdigit()
    return digits and len(content_length) <= _LENGTH_DIGITS and int(content_length) <= limit


def _status_class(status: int | None) -> StatusClass | None:
    """Reduce a status code to its class; None when the request ended without any answer."""
    if status is None:
        return None
    return _STATUS_CLASSES[min(max(status // 100, 2), 5)]  # 1xx counts as 2xx, 6xx and up as 5xx
