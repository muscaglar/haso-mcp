"""What the gate observes and accounts for: every answer a client got, however the app ended.

The request span, the request counter, a mount's 401 towards the back-off, and what the journal
is told.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest
from starlette.types import Receive, Scope, Send

from haso_house.domain import AuditEvent, KeyCheck, KeyStatus, Mount
from haso_house.ports import AuthFailure, GateRule, LogEvent, MetricName, SpanName, StatusClass
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    RETIRED_NODE_KEY,
    FakeClock,
    InMemoryAuditSink,
    RecordingTelemetry,
    StaticClientDirectory,
)
from haso_mcp.gate import PreAuthGate, ResponseJournal
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import (
    HOST_HEADER,
    KEY_HEADER,
    SETTINGS,
    UNKNOWN_KEY,
    KeyedApp,
    ScriptedApp,
    answer,
    bearer,
    browser,
    drive,
    read_body,
    refusals,
)

WAIT_S = 5.0
"""A real-time bound on waits that need no virtual time: a stuck one fails instead of hanging."""


@dataclass
class RecordingJournal:
    """A `ResponseJournal` that remembers what the gate told it."""

    seen: list[tuple[Mount | None, int, bool, KeyCheck | None]] = field(
        default_factory=list[tuple[Mount | None, int, bool, KeyCheck | None]]
    )

    async def observe(
        self, mount: Mount | None, status: int, presented: bool, check: KeyCheck | None
    ) -> None:
        self.seen.append((mount, status, presented, check))


@dataclass
class CountingDirectory:
    """Counts how often the gate has a key checked, and remembers nothing about the key."""

    directory: StaticClientDirectory
    checks: int = 0

    def authenticate(self, presented_key: str) -> KeyCheck:
        self.checks += 1
        return self.directory.authenticate(presented_key)


@pytest.fixture
def heard() -> RecordingJournal:
    return RecordingJournal()


@pytest.fixture
def keys(directory: StaticClientDirectory) -> CountingDirectory:
    return CountingDirectory(directory)


@pytest.fixture
def watched_gate(
    app: KeyedApp,
    keys: CountingDirectory,
    heard: RecordingJournal,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
) -> PreAuthGate:
    journal: ResponseJournal = heard
    return PreAuthGate(app, SETTINGS, keys.authenticate, journal, clock, telemetry)


@pytest.mark.parametrize(
    ("path", "mount"),
    [
        ("/voice/mcp", Mount.VOICE),
        ("/voice", Mount.VOICE),
        ("/operator/mcp", Mount.OPERATOR),
        ("/household/mcp", Mount.HOUSEHOLD),
        ("/hooks/announce", None),  # the route is gone, and the gate knows no such mount
        ("/healthz", None),
        ("/metrics", None),
        ("/voicemail", None),
        ("/", None),
    ],
)
async def test_the_mount_comes_from_the_path(
    gate_over: GateFactory, telemetry: RecordingTelemetry, path: str, mount: Mount | None
) -> None:
    await drive(gate_over(ScriptedApp()), path)

    (span,) = telemetry.spans_named(SpanName.HTTP_REQUEST)
    assert span.attributes["mount"] is mount
    assert span.parent is None and span.finished
    assert telemetry.total(MetricName.HTTP_REQUESTS, mount=mount) == 1


@pytest.mark.parametrize(
    ("status", "status_class"),
    [
        (101, StatusClass.SUCCESS),  # below the classes: counted with 2xx
        (200, StatusClass.SUCCESS),
        (202, StatusClass.SUCCESS),
        (307, StatusClass.REDIRECT),
        (404, StatusClass.CLIENT_ERROR),
        (503, StatusClass.SERVER_ERROR),
        (600, StatusClass.SERVER_ERROR),  # above them: counted with 5xx
    ],
)
async def test_every_answer_is_a_span_and_a_count_by_status_class(
    gate_over: GateFactory, telemetry: RecordingTelemetry, status: int, status_class: StatusClass
) -> None:
    answer = await drive(gate_over(ScriptedApp(status=status)))

    assert answer.status == status
    (span,) = telemetry.spans_named(SpanName.HTTP_REQUEST)
    assert span.attributes == {"mount": Mount.VOICE, "status_class": status_class}
    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=status_class) == 1
    assert len(telemetry.metrics) == 1


@pytest.mark.parametrize("status", [400, 404, 405, 406])
async def test_a_4xx_of_the_app_that_is_no_auth_failure_leaves_one_line_with_its_status(
    gate_over: GateFactory, telemetry: RecordingTelemetry, status: int
) -> None:
    await drive(gate_over(ScriptedApp(status=status)))

    (line,) = telemetry.events
    assert line.event is LogEvent.HTTP_REQUEST_REJECTED
    assert line.fields == {"mount": Mount.VOICE, "http_status": status}


@pytest.mark.parametrize("status", [200, 307, 503])
async def test_no_other_answer_is_called_rejected(
    gate: PreAuthGate, gate_over: GateFactory, telemetry: RecordingTelemetry, status: int
) -> None:
    await drive(gate_over(ScriptedApp(status=status)))
    with pytest.raises(RuntimeError):
        await drive(gate_over(ScriptedApp(error=RuntimeError("no answer at all"))))
    await drive(gate, headers=[HOST_HEADER, (b"cf-ray", b"1")])  # the gate's own 403
    await drive(gate)  # the mount's 401
    await drive(gate, "/operator/mcp", headers=[HOST_HEADER, KEY_HEADER])  # the mount's 403

    assert [line.event for line in telemetry.events] == [
        LogEvent.HTTP_GATE_REFUSED,
        LogEvent.AUTH_FAILED,
        LogEvent.AUTH_FAILED,
    ]


async def test_a_refusal_by_the_gate_is_a_request_like_any_other(
    gate: PreAuthGate, telemetry: RecordingTelemetry
) -> None:
    await drive(gate, headers=[HOST_HEADER, (b"cf-ray", b"1")])

    (span,) = telemetry.spans_named(SpanName.HTTP_REQUEST)
    assert span.attributes["status_class"] is StatusClass.CLIENT_ERROR
    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=StatusClass.CLIENT_ERROR) == 1


async def test_the_apps_own_spans_nest_inside_the_request_span(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    async def traced_app(scope: Scope, receive: Receive, send: Send) -> None:
        with telemetry.span(SpanName.TOOL_CALL):
            await ScriptedApp()(scope, receive, send)

    await drive(gate_over(traced_app))

    (inner,) = telemetry.spans_named(SpanName.TOOL_CALL)
    assert inner.parent is telemetry.spans_named(SpanName.HTTP_REQUEST)[0]


async def test_a_crash_of_the_app_rises_untouched_and_counts_as_5xx(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    gate = gate_over(ScriptedApp(error=RuntimeError("a bug behind the gate")))

    with pytest.raises(RuntimeError, match="a bug behind the gate"):
        await drive(gate)

    (span,) = telemetry.spans_named(SpanName.HTTP_REQUEST)
    assert span.error_type == "RuntimeError"
    assert span.attributes["status_class"] is StatusClass.SERVER_ERROR
    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=StatusClass.SERVER_ERROR) == 1


async def test_a_crash_after_the_answer_keeps_the_class_of_what_the_client_got(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    gate = gate_over(ScriptedApp(status=200, error_after_answer=RuntimeError("too late")))

    with pytest.raises(RuntimeError):
        await drive(gate)

    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=StatusClass.SUCCESS) == 1


async def test_an_app_that_never_answers_is_counted_without_a_status_class(
    watched_gate: PreAuthGate,
    app: KeyedApp,
    telemetry: RecordingTelemetry,
    heard: RecordingJournal,
) -> None:
    app.silent = True

    answer = await drive(watched_gate, "/healthz")

    assert answer.status is None
    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=None) == 1
    assert heard.seen == []


async def test_a_cancelled_request_stays_cancelled_and_leaves_a_finished_span(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    reached = asyncio.Event()

    async def hangs(scope: Scope, receive: Receive, send: Send) -> None:
        reached.set()
        await asyncio.Event().wait()

    request = asyncio.ensure_future(drive(gate_over(hangs)))
    await asyncio.wait_for(reached.wait(), WAIT_S)
    request.cancel()

    with pytest.raises(asyncio.CancelledError):
        await request
    (span,) = telemetry.spans_named(SpanName.HTTP_REQUEST)
    assert span.finished and span.error_type is None
    assert telemetry.total(MetricName.HTTP_REQUESTS, status_class=None) == 1


async def test_the_journal_hears_every_answer_of_the_app_with_what_the_key_turned_out_to_be(
    watched_gate: PreAuthGate, heard: RecordingJournal
) -> None:
    async with browser(watched_gate) as http:
        await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))
        await http.post("/voice/mcp", headers=bearer(RETIRED_NODE_KEY))
        await http.post("/operator/mcp", headers=bearer(UNKNOWN_KEY))
        await http.post("/household/mcp")
        await http.get("/healthz")

    told = [(mount, status, presented) for mount, status, presented, _ in heard.seen]
    assert told == [
        (Mount.VOICE, 200, True),
        (Mount.VOICE, 401, True),
        (Mount.OPERATOR, 401, True),
        (Mount.HOUSEHOLD, 401, False),
        (None, 200, False),
    ]
    checks = [check for _, _, _, check in heard.seen]
    assert [None if check is None else check.status for check in checks] == [
        KeyStatus.VALID,
        KeyStatus.EXPIRED,
        KeyStatus.UNKNOWN,
        None,
        None,
    ]


async def test_the_journal_is_not_told_of_the_gates_own_refusals(
    watched_gate: PreAuthGate, heard: RecordingJournal
) -> None:
    await drive(watched_gate, headers=[HOST_HEADER, (b"x-forwarded-for", b"::1")])
    await drive(watched_gate, headers=[(b"host", b"elm-cottage.example")])

    assert heard.seen == [], "a 403 of the gate is not an authentication failure"


async def test_a_key_is_checked_at_most_once_per_request(
    watched_gate: PreAuthGate, keys: CountingDirectory
) -> None:
    async with browser(watched_gate) as http:
        await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))
        assert keys.checks == 1
        await http.post("/voice/mcp", headers=bearer(RETIRED_NODE_KEY))
        assert keys.checks == 2
        await http.post("/voice/mcp")
        assert keys.checks == 2, "no key, nothing to check"


async def test_a_request_the_rules_refuse_has_no_key_checked_at_all(
    watched_gate: PreAuthGate, keys: CountingDirectory
) -> None:
    key = (b"authorization", f"Bearer {KITCHEN_NODE_KEY}".encode())

    await drive(watched_gate, headers=[HOST_HEADER, key, (b"cf-connecting-ip", b"::1")])

    assert keys.checks == 0


async def test_the_key_is_read_as_the_sdk_reads_it_first_header_any_case_of_the_scheme(
    watched_gate: PreAuthGate, heard: RecordingJournal
) -> None:
    first = (b"Authorization", f"BEARER {KITCHEN_NODE_KEY}".encode())
    second = (b"authorization", f"Bearer {UNKNOWN_KEY}".encode())

    await drive(watched_gate, headers=[HOST_HEADER, first, second])

    (_, _, presented, check) = heard.seen[0]
    assert presented and check is not None and check.status is KeyStatus.VALID


@pytest.mark.parametrize("credentials", [b"Bearer ", b"Basic ZWxtOmVsbQ==", b"bearer"])
async def test_a_header_without_a_bearer_key_counts_as_no_key_and_nothing_is_checked(
    watched_gate: PreAuthGate, heard: RecordingJournal, keys: CountingDirectory, credentials: bytes
) -> None:
    await drive(watched_gate, headers=[HOST_HEADER, (b"authorization", credentials)])

    assert heard.seen == [(Mount.VOICE, 401, False, None)]
    assert keys.checks == 0


def failures(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    """The (mount, failure) of every `auth.failed` line, in order."""
    lines = telemetry.events_named(LogEvent.AUTH_FAILED)
    return [(line.fields["mount"], line.fields["failure"]) for line in lines]


async def test_a_401_followed_by_a_crash_of_the_app_is_still_counted_journaled_and_raised(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp(status=401, error_after_answer=RuntimeError("after the answer"))
    gate = gate_over(app)

    for _ in range(5):
        with pytest.raises(RuntimeError, match="after the answer"):
            await drive(gate)

    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)] * 5, "once per answer"
    assert telemetry.total(MetricName.AUTH_FAILURES) == 5
    assert [(record.event, record.count) for record in audit.records] == [
        (AuditEvent.MISSING_KEY, 1)
    ]
    assert len(telemetry.events_named(LogEvent.AUTH_BACKOFF)) == 1

    turned_away = await drive(gate)

    assert turned_away.status == 429
    assert app.calls == 5, "the five 401 answers counted: the sixth request is backed off"
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.BACKOFF)]


async def test_a_401_followed_by_cancellation_is_still_counted_and_journaled(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    answered = asyncio.Event()

    async def answers_401_and_lingers(scope: Scope, receive: Receive, send: Send) -> None:
        await read_body(receive)
        await answer(send, 401)
        answered.set()
        await asyncio.Event().wait()

    gate = gate_over(answers_401_and_lingers)
    for _ in range(5):
        answered.clear()
        request = asyncio.ensure_future(drive(gate))
        await asyncio.wait_for(answered.wait(), WAIT_S)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)] * 5
    assert [record.count for record in audit.records] == [1]
    assert (await drive(gate)).status == 429, "cancelled or not, those were five 401 answers"


async def test_a_crash_before_any_answer_is_nobodys_authentication_failure(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    gate = gate_over(ScriptedApp(error=RuntimeError("a bug behind the gate")))

    with pytest.raises(RuntimeError):
        await drive(gate)

    assert failures(telemetry) == [] and audit.records == []


async def test_a_401_outside_the_mounts_counts_towards_nothing(
    gate_over: GateFactory, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp(status=401)  # answers 401 everywhere, also where nobody authenticates
    gate = gate_over(app)

    elsewhere = [(await drive(gate, "/elsewhere")).status for _ in range(20)]
    on_the_mount = await drive(gate, "/voice/mcp")

    assert elsewhere == [401] * 20
    assert on_the_mount.status == 401, "answered by the app: those twenty backed nobody off"
    assert app.calls == 21
    assert telemetry.events_named(LogEvent.AUTH_BACKOFF) == []
    assert failures(telemetry) == [(Mount.VOICE, AuthFailure.MISSING)], "only the mount's 401"
    assert len(audit.records) == 1
