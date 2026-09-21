"""The gate and the journal together, over HTTP: every 401 and 403 ends up classified and audited.

The app behind the gate answers as the real mounts do, the keys are the published Elm Cottage
test keys, and the assertions read the audit trail and the telemetry an operator would read.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

import pytest

from haso_house.domain.audit import AuditEvent, AuditKind
from haso_house.domain.clients import ClientKind
from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import AuthFailure
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_clients import StaticClientDirectory
from haso_mcp import gate as gate_module
from haso_mcp.auth_journal import AuthJournal
from haso_mcp.gate import PreAuthGate
from tests.http_gate.harness import (
    HOST_HEADER,
    KEY_HEADER,
    LOCAL_PEER,
    SETTINGS,
    UNKNOWN_KEY,
    bearer,
    browser,
    http_scope,
)
from tests.http_gate.inner_app import KeyedApp
from tests.http_gate.sinks import TroubledSink

MOUNTS = {
    "/voice/mcp": Mount.VOICE,
    "/operator/mcp": Mount.OPERATOR,
    "/hooks/announce": Mount.HOOKS,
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
    Refused(
        "/hooks/announce",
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
        ("/hooks/announce", AUTOMATIONS_KEY),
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


async def test_a_flood_of_bad_keys_is_one_audit_record_a_minute(
    gate: PreAuthGate, audit: InMemoryAuditSink, telemetry: RecordingTelemetry, clock: FakeClock
) -> None:
    async with browser(gate) as http:
        for _ in range(4):
            await http.post("/voice/mcp", headers=bearer(UNKNOWN_KEY))
        await clock.advance(60.0)
        ok = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))

    assert ok.status_code == 200
    assert [record.count for record in audit.records] == [1, 3], "the kitchen's call flushed it"
    assert telemetry.total(MetricName.AUTH_FAILURES) == 4


async def test_an_audit_trail_that_cannot_be_written_changes_no_answer(
    gate: PreAuthGate, audit: InMemoryAuditSink
) -> None:
    audit.failing = True
    async with browser(gate) as http:
        refused = await http.post("/voice/mcp")
        served = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))

    assert (refused.status_code, served.status_code) == (401, 200)


async def test_an_audit_sink_that_raises_anything_at_all_changes_no_answer_either(
    app: KeyedApp, directory: StaticClientDirectory, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    sink = TroubledSink()
    sink.error = OSError("no space left on the device")
    journal = AuthJournal(sink, clock, telemetry)
    gate = PreAuthGate(app, SETTINGS, directory.authenticate, journal, clock, telemetry)

    async with browser(gate) as http:
        refused = await http.post("/voice/mcp")
        served = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))

    assert (refused.status_code, served.status_code) == (401, 200)
    (line,) = telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED)
    assert line.fields["error_type"] == "OSError"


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


def test_what_the_gate_reads_from_a_request_never_shows_the_key_when_printed() -> None:
    # Private on purpose, and reached into on purpose: a traceback that prints local variables
    # would print this object, and nothing on the public surface can show that it is safe.
    request_facts = getattr(gate_module, "_RequestFacts")  # noqa: B009

    facts = request_facts.of(http_scope("/voice/mcp", [HOST_HEADER, KEY_HEADER], LOCAL_PEER))

    assert facts.bearer_key == KITCHEN_NODE_KEY, "the key was read"
    assert KITCHEN_NODE_KEY not in repr(facts)
