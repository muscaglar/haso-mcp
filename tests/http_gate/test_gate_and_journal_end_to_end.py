"""The gate and the journal together, over HTTP: every 401 and 403 ends up classified and audited.

The app behind the gate answers as the real mounts do, the keys are the published Elm Cottage
test keys, and the assertions read the audit trail and the telemetry an operator would read.
What the gate tells a journal is test_gate_observation.py (a recording journal); what the journal
does with it, coalescing and a sink in trouble included, is test_auth_journal*.py.
"""

from __future__ import annotations

import traceback
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

import pytest
from starlette.types import Message

from haso_house.domain import AuditEvent, AuditKind, ClientKind, Mount
from haso_house.ports import AuthFailure, LogEvent, MetricName
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    InMemoryAuditSink,
    RecordingTelemetry,
)
from haso_mcp.auth_journal import AuthJournal
from haso_mcp.gate import PreAuthGate
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import (
    HOST_HEADER,
    KEY_HEADER,
    LOCAL_PEER,
    UNKNOWN_KEY,
    ScriptedApp,
    bearer,
    browser,
    http_scope,
)

MOUNTS = {
    "/voice/mcp": Mount.VOICE,
    "/operator/mcp": Mount.OPERATOR,
    "/household/mcp": Mount.HOUSEHOLD,
}
_MISSING, _UNKNOWN, _EXPIRED = AuthFailure.MISSING, AuthFailure.UNKNOWN_KEY, AuthFailure.EXPIRED_KEY
_SUSPENDED, _WRONG_MOUNT = AuthFailure.SUSPENDED, AuthFailure.WRONG_MOUNT


@dataclass(frozen=True)
class Refused:
    """One way to be turned away, and what the trail should say about it."""

    path: str
    headers: dict[str, str]
    status: int
    failure: AuthFailure
    event: AuditEvent
    owner: tuple[str, ClientKind] | None = None


CASES = [
    Refused("/voice/mcp", {}, 401, _MISSING, AuditEvent.MISSING_KEY),
    Refused("/voice/mcp", bearer(UNKNOWN_KEY), 401, _UNKNOWN, AuditEvent.UNKNOWN_KEY),
    Refused(
        "/voice/mcp",
        bearer(RETIRED_NODE_KEY),
        401,
        _EXPIRED,
        AuditEvent.EXPIRED_KEY,
        ("retired-node", ClientKind.VOICE),
    ),
    Refused(
        "/voice/mcp",
        bearer(LOUNGE_NODE_KEY),
        403,
        _SUSPENDED,
        AuditEvent.SUSPENDED,
        ("lounge-node", ClientKind.VOICE),
    ),
    Refused(
        "/voice/mcp",
        bearer(LAPTOP_KEY),
        403,
        _WRONG_MOUNT,
        AuditEvent.WRONG_MOUNT,
        ("laptop", ClientKind.OPERATOR),
    ),
    Refused(
        "/operator/mcp",
        bearer(KITCHEN_NODE_KEY),
        403,
        _WRONG_MOUNT,
        AuditEvent.WRONG_MOUNT,
        ("kitchen-node", ClientKind.VOICE),
    ),
]


@pytest.mark.parametrize("case", CASES, ids=[f"{c.path}-{c.failure.value}" for c in CASES])
async def test_each_refusal_is_classified_logged_counted_and_audited(
    gate: PreAuthGate, audit: InMemoryAuditSink, telemetry: RecordingTelemetry, case: Refused
) -> None:
    mount = MOUNTS[case.path]
    async with browser(gate) as http:
        response = await http.post(case.path, headers=case.headers)

    assert response.status_code == case.status
    (line,) = telemetry.events_named(LogEvent.AUTH_FAILED)
    assert line.fields == {"mount": mount, "failure": case.failure}
    assert telemetry.total(MetricName.AUTH_FAILURES, mount=mount, failure=case.failure) == 1
    (record,) = audit.of_kind(AuditKind.AUTH)
    assert (record.event, record.count) == (case.event, 1)
    owner = None if record.client_id is None else (record.client_id, record.client_kind)
    assert owner == case.owner


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("/voice/mcp", KITCHEN_NODE_KEY),
        ("/operator/mcp", LAPTOP_KEY),
    ],
)
async def test_a_key_in_the_right_place_leaves_no_trace_in_the_journal(
    gate: PreAuthGate, audit: InMemoryAuditSink, telemetry: RecordingTelemetry, path: str, key: str
) -> None:
    async with browser(gate) as http:
        response = await http.post(path, headers=bearer(key))

    assert response.status_code == 200
    assert audit.records == []
    assert telemetry.events == []


def strings_held_by(thing: object, seen: set[int]) -> Iterator[str]:
    """Walk the gate's and the journal's own objects, and every container, for text."""
    if id(thing) in seen:
        return
    seen.add(id(thing))
    if isinstance(thing, str | bytes):
        yield thing if isinstance(thing, str) else thing.decode("latin-1")
    elif isinstance(thing, dict):
        for key, value in cast("dict[object, object]", thing).items():
            yield from strings_held_by(key, seen)
            yield from strings_held_by(value, seen)
    elif isinstance(thing, list | tuple | set | frozenset):
        for item in cast("list[object]", thing):
            yield from strings_held_by(item, seen)
    elif type(thing).__module__.startswith("haso_mcp"):
        names = [*getattr(thing, "__dict__", {}), *getattr(type(thing), "__slots__", ())]
        for name in names:
            yield from strings_held_by(getattr(thing, name), seen)


async def test_the_presented_key_is_never_logged_audited_or_kept(
    gate: PreAuthGate,
    journal: AuthJournal,
    audit: InMemoryAuditSink,
    telemetry: RecordingTelemetry,
) -> None:
    keys = [UNKNOWN_KEY, RETIRED_NODE_KEY, LOUNGE_NODE_KEY, LAPTOP_KEY, KITCHEN_NODE_KEY]
    async with browser(gate) as http:
        for key in keys * 6:  # enough to be backed off as well
            await http.post("/voice/mcp", headers=bearer(key))

    written = repr((telemetry.events, telemetry.spans, telemetry.metrics, audit.records))
    kept = list(strings_held_by([gate, journal], set()))
    assert "127.0.0.1" in kept, "the walk does reach the table of failing peers"
    for key in keys:
        assert key not in written
        assert not [text for text in kept if key in text]


class _Unprinted(list[tuple[bytes, bytes]]):
    """Request headers whose repr shows nothing, so that the ASGI scope (which holds the key in
    every server there is) stays out of the picture: what is left is what the GATE made of it."""

    def __repr__(self) -> str:
        return "<headers>"


async def test_a_traceback_with_local_variables_through_the_gate_never_shows_the_key(
    gate_over: GateFactory,
) -> None:
    # An error reporter that prints locals (`capture_locals`, a debugger's post-mortem, a crash
    # collector) prints every frame of the gate a crashing app is called through, and with them
    # whatever the gate read from the request and kept in a variable.
    gate = gate_over(ScriptedApp(error=RuntimeError("a bug behind the gate")))
    scope = http_scope("/voice/mcp", (), LOCAL_PEER)
    scope["headers"] = _Unprinted([HOST_HEADER, KEY_HEADER])

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_: Message) -> None:
        raise AssertionError("the app crashed before any answer")

    with pytest.raises(RuntimeError) as crash:
        await gate(scope, receive, send)

    frames = traceback.TracebackException.from_exception(crash.value, capture_locals=True)
    printed = "".join(frames.format())
    assert "Mount.VOICE" in printed, "the gate's own reading of the request was printed"
    assert KITCHEN_NODE_KEY not in printed
