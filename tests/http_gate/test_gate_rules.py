"""The gate's request rules: no proxy headers, a pinned Host, the order they apply in.

Also here: `GateSettings` refuses values that would switch a rule off without a sound, and
connections that are not HTTP requests (`lifespan` passes, a WebSocket is closed).
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest
from starlette.types import Message

from haso_house.domain import InvalidValueError, Mount
from haso_house.ports import GateRule, LogEvent, LogLevel, MetricName
from haso_house.testing import KITCHEN_NODE_KEY, RecordingTelemetry
from haso_mcp.gate import GateSettings, PreAuthGate
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import (
    HOST_HEADER,
    KEY_HEADER,
    MOUNT_PATHS,
    SETTINGS,
    KeyedApp,
    ScriptedApp,
    bearer,
    browser,
    drive,
    refusals,
)


@pytest.mark.parametrize("header", ["CF-Connecting-IP", "Cf-Ray", "X-Forwarded-For"])
async def test_a_proxy_header_is_refused_before_the_app_sees_anything(
    gate: PreAuthGate, app: KeyedApp, telemetry: RecordingTelemetry, header: str
) -> None:
    async with browser(gate) as http:
        response = await http.post(
            "/voice/mcp", headers={**bearer(KITCHEN_NODE_KEY), header: "198.51.100.7"}
        )

    assert response.status_code == 403
    assert app.calls == 0
    assert "198.51.100.7" not in response.text
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.PROXY_HEADER)]
    assert telemetry.total(MetricName.GATE_REFUSALS, rule=GateRule.PROXY_HEADER) == 1
    assert telemetry.events_named(LogEvent.HTTP_GATE_REFUSED)[0].level is LogLevel.WARNING


async def test_a_proxy_header_is_recognised_however_the_server_spelt_its_name(
    gate: PreAuthGate, app: KeyedApp
) -> None:
    answer = await drive(gate, headers=[HOST_HEADER, KEY_HEADER, (b"X-FORWARDED-FOR", b"::1")])

    assert answer.status == 403
    assert app.calls == 0


def _host(value: bytes) -> list[tuple[bytes, bytes]]:
    return [(b"host", value), KEY_HEADER]


NOT_SERVED = {
    "another-name": _host(b"elm-cottage.example"),
    "our-name-as-a-prefix": _host(b"127.0.0.1.elm.example:8765"),
    "our-name-as-userinfo": _host(b"localhost:80@elm.example"),
    "ipv6-loopback": _host(b"[::1]:8765"),
    "no-host": [KEY_HEADER],
    "two-hosts": [HOST_HEADER, (b"host", b"elm-cottage.example"), KEY_HEADER],
    "empty-port": _host(b"127.0.0.1:"),
    "port-not-ascii-digits": _host(b"127.0.0.1:87\xb265"),
    "the-pattern-itself": _host(b"127.0.0.1:*"),
}


@pytest.mark.parametrize("case", list(NOT_SERVED))
async def test_a_foreign_missing_doubled_or_malformed_host_is_answered_421(
    gate: PreAuthGate, app: KeyedApp, telemetry: RecordingTelemetry, case: str
) -> None:
    answer = await drive(gate, headers=NOT_SERVED[case])

    assert answer.status == 421
    assert app.calls == 0
    assert answer.body == b"host not served\n", "one fixed line: the Host is never repeated"
    assert refusals(telemetry) == [(Mount.VOICE, GateRule.HOST_MISMATCH)]


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:1", "LOCALHOST:8765", "localhost"])
async def test_an_any_port_pattern_allows_that_name_with_any_port_or_none(
    gate: PreAuthGate, host: str
) -> None:
    answer = await drive(gate, headers=[(b"host", host.encode()), KEY_HEADER])

    assert answer.status == 200


async def test_an_exact_pattern_allows_only_that_host_and_port(gate_over: GateFactory) -> None:
    settings = GateSettings(allowed_hosts=("Elm-Cottage.example:8765",))
    gate = gate_over(ScriptedApp(), settings)

    exact = await drive(gate, headers=[(b"host", b"elm-cottage.example:8765")])
    other_port = await drive(gate, headers=[(b"host", b"elm-cottage.example:9000")])

    assert (exact.status, other_port.status) == (200, 421)


async def test_with_no_allowed_host_nothing_is_served(gate_over: GateFactory) -> None:
    gate = gate_over(ScriptedApp(), GateSettings(allowed_hosts=()))

    assert (await drive(gate)).status == 421


async def test_a_refusal_is_one_fixed_line_of_plain_text(gate: PreAuthGate) -> None:
    answer = await drive(gate, headers=[(b"host", b"elm-cottage.example")])

    assert answer.headers["content-type"] == "text/plain"
    assert answer.headers["content-length"] == str(len(answer.body))
    assert answer.body == b"host not served\n"


@pytest.mark.parametrize("path", list(MOUNT_PATHS))
@pytest.mark.parametrize("method", ["GET", "HEAD", "DELETE", "OPTIONS", "post"])
async def test_a_mount_takes_a_post_and_nothing_else(
    gate: PreAuthGate, app: KeyedApp, telemetry: RecordingTelemetry, path: str, method: str
) -> None:
    # The SDK opens an event stream for a GET. Whose key it is makes no difference: none is read.
    for headers in ([HOST_HEADER, KEY_HEADER], [HOST_HEADER]):
        answer = await drive(gate, path, headers=headers, method=method)
        assert (answer.status, answer.headers["allow"]) == (405, "POST")

    assert app.calls == 0
    assert refusals(telemetry) == [(MOUNT_PATHS[path], GateRule.METHOD)] * 2


async def test_a_plain_route_is_asked_with_any_method(gate: PreAuthGate, app: KeyedApp) -> None:
    await drive(gate, "/healthz", method="GET")

    assert app.calls == 1


async def test_the_rules_are_applied_in_order_proxy_then_host_then_method_then_size(
    gate: PreAuthGate, telemetry: RecordingTelemetry
) -> None:
    wrong_host, proxied, too_long = (
        (b"host", b"elm.example"),
        (b"cf-ray", b"1"),
        (b"content-length", b"x"),
    )

    await drive(gate, headers=[wrong_host, too_long, proxied], method="GET")
    await drive(gate, headers=[wrong_host, too_long], method="GET")
    await drive(gate, headers=[HOST_HEADER, too_long], method="GET")
    await drive(gate, headers=[HOST_HEADER, too_long])

    assert [rule for _, rule in refusals(telemetry)] == [
        GateRule.PROXY_HEADER,
        GateRule.HOST_MISMATCH,
        GateRule.METHOD,
        GateRule.BODY_TOO_LARGE,
    ]


@pytest.mark.parametrize(
    "values",
    [
        {"backoff_after": 0},
        {"backoff_base_s": 0.0},
        {"backoff_max_s": 0.0},
        {"backoff_base_s": 2.0, "backoff_max_s": 1.0},
        {"backoff_base_s": math.nan},
        {"backoff_max_s": math.nan},
        {"backoff_max_s": math.inf},
        {"max_body_bytes": -1},
    ],
    ids=lambda values: ",".join(f"{name}={value}" for name, value in values.items()),
)
def test_a_value_that_would_switch_a_rule_off_is_refused(values: dict[str, float]) -> None:
    smallest = GateSettings(
        allowed_hosts=(), max_body_bytes=0, backoff_after=1, backoff_base_s=0.5, backoff_max_s=0.5
    )

    assert smallest.backoff_after == 1, "the smallest values that still enforce every rule"
    with pytest.raises(InvalidValueError):
        replace(SETTINGS, **values)


async def test_lifespan_passes_through_untouched_and_unobserved(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp()
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        sent.append(message)

    await gate_over(app)({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)

    assert app.calls == 1
    assert telemetry.spans == [] and telemetry.metrics == []


async def test_a_websocket_is_closed_before_the_app_sees_it_and_reported_as_a_refusal(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    app = ScriptedApp()
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await gate_over(app)({"type": "websocket", "path": "/voice/mcp", "headers": []}, receive, send)

    assert app.calls == 0
    assert sent == [{"type": "websocket.close", "code": 1008}]
    (refused,) = telemetry.events_named(LogEvent.HTTP_GATE_REFUSED)
    assert refused.fields == {"mount": Mount.VOICE, "rule": GateRule.NOT_HTTP}
    assert telemetry.total(MetricName.GATE_REFUSALS, rule=GateRule.NOT_HTTP) == 1
