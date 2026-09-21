"""What the gate observes: the request span, the request counter, and what it tells the journal."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest
from starlette.types import Receive, Scope, Send

from haso_house.domain.client_keys import KeyCheck, KeyStatus
from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_events import SpanName
from haso_house.ports.telemetry_labels import StatusClass
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, RETIRED_NODE_KEY
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_clients import StaticClientDirectory
from haso_mcp.gate import PreAuthGate, ResponseJournal
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import HOST_HEADER, SETTINGS, UNKNOWN_KEY, bearer, browser, drive
from tests.http_gate.inner_app import KeyedApp, ScriptedApp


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
        ("/hooks/announce", Mount.HOOKS),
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
    await reached.wait()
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
        await http.post("/hooks/announce")
        await http.get("/healthz")

    told = [(mount, status, presented) for mount, status, presented, _ in heard.seen]
    assert told == [
        (Mount.VOICE, 200, True),
        (Mount.VOICE, 401, True),
        (Mount.OPERATOR, 401, True),
        (Mount.HOOKS, 401, False),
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
