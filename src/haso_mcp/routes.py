"""The plain HTTP routes beside the two MCP mounts: liveness, metrics and the announce hook.

`/healthz` and `/metrics` hold no logic. `POST /hooks/announce` is how a Home Assistant automation
asks a node to say something (docs/CONTRACTS.md section 6). The MCP SDK authenticates its own
endpoint only, so the hook checks the bearer key ITSELF, builds the `CallContext` from that key and
maps the use case's `ToolEnvelope` onto the documented HTTP statuses. The pre-authentication gate
wraps every route and is the one place that logs and audits the 401s and 403s answered here.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import cast

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import ENTRY_POINTS, EntryPoint, serves
from haso_house.domain.envelope import REASON_STATUS, EnvelopeStatus, ToolEnvelope
from haso_house.domain.ids import ClientId, RequestId
from haso_house.domain.outbox import AnnouncementDraft, OutboxPriority
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.turn import TurnClaims
from haso_house.ports.admission import CallGuard
from haso_house.ports.application import AnnounceUseCase
from haso_house.ports.client_state import ClientDirectory
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
"""The text exposition format every Prometheus scraper reads."""

BODY_READ_TIMEOUT_S = 10.0
"""How long the hook waits for a request body. A body that stalls is an unusable request."""

MAX_TARGET_LENGTH = 128
"""No client id comes near this, so a longer `target` is refused without being looked up."""

_BEARER = "bearer "
_ACCEPTED = 202
_BAD_REQUEST = 400
_UNAUTHORIZED = 401
_BODY_FIELDS = frozenset({"target", "text", "priority", "ttl_s"})
_DOCUMENTED_STATUS: Mapping[ReasonCode, int] = {
    ReasonCode.INVALID_ARGUMENTS: _BAD_REQUEST,
    ReasonCode.SCOPE_MISSING: 403,
    ReasonCode.CLIENT_SUSPENDED: 403,
    ReasonCode.UNKNOWN_CLIENT: 404,
    ReasonCode.RATE_LIMITED: 429,
    ReasonCode.OUTBOX_FULL: 429,
    ReasonCode.HOUSE_UNAVAILABLE: 503,
}


def _status_of(reason: ReasonCode) -> int:
    undocumented = 503 if REASON_STATUS[reason] is EnvelopeStatus.UNAVAILABLE else 500
    return _DOCUMENTED_STATUS.get(reason, undocumented)


HTTP_STATUS_OF: Mapping[ReasonCode, int] = MappingProxyType(
    {reason: _status_of(reason) for reason in ReasonCode}
)
"""The HTTP status the announce hook answers each reason code with (`ok` is 202).

Complete, so a lookup can never fail: the seven codes of docs/CONTRACTS.md section 6, 503 for any
other `unavailable` code, and 500 for a code the hook's contract does not allow, because that is
a slip of the server and must not be presented as the caller's mistake.
"""


def build_routes(
    *,
    announce: AnnounceUseCase,
    clients: ClientDirectory,
    guard: CallGuard,
    metrics_page: Callable[[], bytes],
    clock: Clock,
    ids: IdSource,
    telemetry: Telemetry,
) -> list[Route]:
    """Build the three plain routes for the ASGI composition to mount beside the MCP servers.

    Args:
        announce: The use case behind `POST /hooks/announce`.
        clients: Who the clients are; the hook authenticates its bearer key here.
        guard: Admission and accounting for a hook call that never reaches the use case.
        metrics_page: Renders the Prometheus text page. The composition root supplies it, so
            this module imports no metrics library.
        clock: Time, and the bound on reading a request body.
        ids: Where request ids come from.
        telemetry: Logs and spans of the hook.
    """
    hook = AnnounceHook(announce, clients, guard, clock, ids, telemetry)

    async def healthz(_request: Request) -> Response:
        # Liveness ONLY: no dependency is asked, so it answers while Home Assistant is down, and it
        # tells an unauthenticated caller nothing but that the process runs.
        return JSONResponse({"status": "ok"})

    async def metrics(_request: Request) -> Response:
        return Response(metrics_page(), media_type=PROMETHEUS_CONTENT_TYPE)

    return [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/metrics", metrics, methods=["GET"]),
        Route("/hooks/announce", hook.handle, methods=["POST"]),
    ]


@dataclass(frozen=True, slots=True)
class AnnounceHook:
    """`POST /hooks/announce`: authenticate, build the call context, answer with an envelope.

    The caller is whoever the bearer key belongs to, never anything the body says. The key is
    checked before a byte of the body is read, and neither the key nor the announcement text is
    ever handed to telemetry. The fields are the collaborators `build_routes` documents.
    """

    announce: AnnounceUseCase
    clients: ClientDirectory
    guard: CallGuard
    clock: Clock
    ids: IdSource
    telemetry: Telemetry

    async def handle(self, request: Request) -> Response:
        """Answer one hook call with the HTTP status and the envelope CONTRACTS.md documents."""
        key = bearer_key(request.headers.get("authorization"))
        client = self.clients.authenticate(key).principal if key is not None else None
        if client is None:
            # Missing, unknown or expired key. No envelope and no telemetry here: the gate sees
            # this response and reports it as `auth.failed`.
            return Response(status_code=_UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})
        ctx = CallContext(
            request_id=RequestId(self.ids.new_id()),
            client=client,
            tool=EntryPoint.HOOK_ANNOUNCE,
            claims=TurnClaims.untrusted(),
            received_at=self.clock.now(),
        )
        with self.telemetry.bound(
            request_id=ctx.request_id,
            client_id=client.client_id,
            client_kind=client.kind.value,
            tool=ctx.tool.value,
        ):
            return await self._serve(ctx, request)

    async def _serve(self, ctx: CallContext, request: Request) -> Response:
        try:
            with self.telemetry.span(SpanName.HOOK_ANNOUNCE) as span:
                envelope = await self._answer(ctx, request)
                span.set(status=envelope.status, reason=envelope.reason)
                self.telemetry.event(
                    LogEvent.HOOK_ANNOUNCE, status=envelope.status, reason=envelope.reason
                )
        except ClientDisconnect:
            # The caller hung up before its body was in, or the gate cut a body over its cap
            # short (the gate then answers 413 itself). An ABANDONED call is not accounted for:
            # no rate-limit token, no audit record, no `hook.announce` line. The failed span is
            # its one trace, and nobody is left to read this answer.
            return Response(status_code=_BAD_REQUEST)
        except Exception as error:
            # A bug in the use case. Starlette answers 500; this line is how an operator who
            # runs without tracing gets to know. The class name only, never the message.
            self.telemetry.event(LogEvent.TOOL_CALL_CRASHED, error_type=type(error).__name__)
            raise
        return _response(envelope)

    async def _answer(self, ctx: CallContext, request: Request) -> ToolEnvelope:
        refusal = mount_refusal(ctx.client)
        if refusal is not None:
            return ToolEnvelope.because(refusal)
        started = self.clock.monotonic()
        try:
            body = await _within(self.clock, request.body(), BODY_READ_TIMEOUT_S)
        except TimeoutError:  # a body that stalls is unusable; a hang-up is for `_serve`
            body = None
        draft = parse_announcement(body)
        if draft is not None:
            return await self.announce.announce(ctx, draft)
        # An unusable body never reaches the use case, so it is admitted (it costs a rate-limit
        # token) and concluded (it is audited) here, like any other call.
        refused = self.guard.admit(ctx)
        if refused is None:
            refused = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
        return await self.guard.conclude(ctx, refused, started)


def bearer_key(header: str | None) -> str | None:
    """Return the key of an `Authorization: Bearer <key>` header, or None when there is none.

    Read exactly as the SDK's bearer backend and the gate read it (the scheme in any case, the
    rest untouched), so that the three can never disagree about which key a request carried.
    """
    if header is None or not header.lower().startswith(_BEARER):
        return None
    return header[len(_BEARER) :] or None


def mount_refusal(client: Client) -> ReasonCode | None:
    """Why the hook turns an authenticated client away with 403, or None to let it in.

    A suspended client, and a key that is not an automation's with `hooks:announce`. The call
    guard repeats the check; this one keeps a voice or operator key from getting as far as having
    its body read. It reads the frozen entry-point catalogue, so the two cannot disagree.
    """
    spec = ENTRY_POINTS[EntryPoint.HOOK_ANNOUNCE]
    if client.suspended:
        return ReasonCode.CLIENT_SUSPENDED
    if not serves(spec.mount, client.kind) or not client.has_scope(spec.scope):
        return ReasonCode.SCOPE_MISSING
    return None


def parse_announcement(body: bytes | None) -> AnnouncementDraft | None:
    """Turn the hook's JSON body into a draft, or None when it is unusable.

    Unusable: no body, malformed JSON, not an object, an unknown or missing field, a wrong type,
    text that is not Unicode text, a `target` longer than any client id, or a value
    `AnnouncementDraft` refuses (text over 300 characters, `ttl_s` outside (0, 3600]). There is
    one answer for all of them and it never repeats what was sent.
    """
    fields = _json_object(body)
    if fields is None or not fields.keys() <= _BODY_FIELDS:
        return None
    try:
        return _draft_of(fields)
    except (ValueError, OverflowError):  # a refused value, an unknown priority, an absurd number
        return None


def _json_object(body: bytes | None) -> dict[str, object] | None:
    if body is None:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):  # bad JSON, bad UTF-8, or nesting deep enough to overflow
        return None
    return cast("dict[str, object]", payload) if isinstance(payload, dict) else None


def _draft_of(fields: Mapping[str, object]) -> AnnouncementDraft:
    target, text = fields.get("target"), fields.get("text")
    if not isinstance(target, str) or not isinstance(text, str):
        raise ValueError("target and text are strings")
    if not 0 < len(target) <= MAX_TARGET_LENGTH:
        raise ValueError("target is a client id")
    # `json` lets a lone surrogate through (`"\ud800"`). Such text cannot be encoded, so once
    # queued it would fail every read of the node's outbox until it expired: refused here, as
    # the ValueError that encoding it raises.
    f"{target}{text}".encode()
    draft = AnnouncementDraft(ClientId(target), text)
    if "priority" in fields:
        draft = replace(draft, priority=OutboxPriority(fields["priority"]))
    if "ttl_s" in fields:
        ttl_s = fields["ttl_s"]
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int | float):
            raise ValueError("ttl_s is a number")
        draft = replace(draft, ttl_s=float(ttl_s))
    return draft


def _response(envelope: ToolEnvelope) -> Response:
    status = _ACCEPTED if envelope.reason is None else HTTP_STATUS_OF[envelope.reason]
    headers: dict[str, str] = {}
    retry_after_s = (envelope.detail or {}).get("retry_after_s")
    limited = envelope.reason is ReasonCode.RATE_LIMITED
    if limited and isinstance(retry_after_s, int | float) and not isinstance(retry_after_s, bool):
        # Whole seconds, rounded UP: a client that waits this long finds a token.
        headers["Retry-After"] = str(max(1, math.ceil(retry_after_s)))
    return JSONResponse(envelope.to_wire(), status_code=status, headers=headers)


async def _within[ResultT](clock: Clock, work: Awaitable[ResultT], seconds: float) -> ResultT:
    # The adapter may not import `haso_house.clock.wait_at_most` (import-linter), so the hook's
    # one bounded wait repeats its semantics: the work is a task owned by this call, and whichever
    # way the call ends that task has finished or has been cancelled AND awaited.
    job = asyncio.ensure_future(work)
    timer = asyncio.ensure_future(clock.sleep(seconds))
    try:
        await asyncio.wait({job, timer}, return_when=asyncio.FIRST_COMPLETED)
        if job.done():
            return job.result()
        raise TimeoutError(f"no request body within {seconds} s")
    finally:
        for task in (job, timer):
            task.cancel()
        await asyncio.gather(job, timer, return_exceptions=True)
