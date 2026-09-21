"""The failed-auth back-off: it slows a peer that keeps failing, and NEVER a valid key.

Every client of a one-machine deployment shares the peer address `127.0.0.1`, so these tests send
the failing node's and the healthy node's requests from the same address on purpose.
"""

from __future__ import annotations

import httpx2
import pytest

from haso_house.domain.entry_points import Mount
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import GateRule
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.gate import GateSettings, PreAuthGate
from tests.http_gate.conftest import GateFactory
from tests.http_gate.harness import (
    HOST,
    OTHER_PEER,
    SETTINGS,
    UNKNOWN_KEY,
    bearer,
    browser,
    drive,
)
from tests.http_gate.inner_app import KeyedApp, ScriptedApp


async def fail(http: httpx2.AsyncClient, times: int, key: str = RETIRED_NODE_KEY) -> list[int]:
    """Present a key that does not work, `times` times; return the statuses."""
    return [(await http.post("/voice/mcp", headers=bearer(key))).status_code for _ in range(times)]


def backoffs(telemetry: RecordingTelemetry) -> list[object]:
    return [event.fields["seconds"] for event in telemetry.events_named(LogEvent.AUTH_BACKOFF)]


async def test_after_five_401_answers_a_request_without_a_valid_key_is_answered_429(
    gate: PreAuthGate, app: KeyedApp, telemetry: RecordingTelemetry
) -> None:
    async with browser(gate) as http:
        assert await fail(http, 5) == [401] * 5
        reached_the_app = app.calls

        response = await http.post("/voice/mcp", headers=bearer(RETIRED_NODE_KEY))

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1"
    assert app.calls == reached_the_app, "a backed-off request never reaches the app"
    assert backoffs(telemetry) == [1.0]
    (started,) = telemetry.events_named(LogEvent.AUTH_BACKOFF)
    assert (started.fields["mount"], started.level) == (Mount.VOICE, LogLevel.WARNING)
    refused = telemetry.events_named(LogEvent.HTTP_GATE_REFUSED)
    assert [(e.fields["mount"], e.fields["rule"]) for e in refused] == [
        (Mount.VOICE, GateRule.BACKOFF)
    ]
    assert telemetry.total(MetricName.GATE_REFUSALS, mount=Mount.VOICE, rule=GateRule.BACKOFF) == 1


async def test_four_failures_are_not_yet_a_back_off(gate: PreAuthGate) -> None:
    async with browser(gate) as http:
        await fail(http, 4)

        response = await http.post("/voice/mcp")

    assert response.status_code == 401, "answered by the app, not by the gate"


async def test_the_retired_nodes_expired_key_never_delays_the_kitchen_nodes_valid_key(
    gate: PreAuthGate, app: KeyedApp
) -> None:
    async with browser(gate) as http:
        assert await fail(http, 5, RETIRED_NODE_KEY) == [401] * 5

        kitchen = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))
        retired = await http.post("/voice/mcp", headers=bearer(RETIRED_NODE_KEY))

    assert kitchen.status_code == 200, "same peer address, valid key: served with no delay"
    assert retired.status_code == 429
    assert app.calls == 5 + 1


@pytest.mark.parametrize(
    "headers",
    [{}, bearer(UNKNOWN_KEY), bearer(RETIRED_NODE_KEY), {"Authorization": "Basic ZWxtOmVsbQ=="}],
    ids=["no-key", "unknown-key", "expired-key", "not-a-bearer-key"],
)
async def test_everything_that_is_not_a_valid_key_is_backed_off(
    gate: PreAuthGate, headers: dict[str, str]
) -> None:
    async with browser(gate) as http:
        await fail(http, 5)

        response = await http.post("/voice/mcp", headers=headers)

    assert response.status_code == 429


async def test_a_suspended_clients_key_is_valid_so_it_gets_its_403_and_not_a_429(
    gate: PreAuthGate,
) -> None:
    async with browser(gate) as http:
        await fail(http, 5)

        response = await http.post("/voice/mcp", headers=bearer(LOUNGE_NODE_KEY))

    assert response.status_code == 403


async def test_the_back_off_doubles_up_to_its_maximum_on_virtual_time(
    gate_over: GateFactory, app: KeyedApp, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    settings = GateSettings(allowed_hosts=SETTINGS.allowed_hosts, backoff_max_s=4.0)
    gate = gate_over(app, settings)
    waits: list[str] = []

    async with browser(gate) as http:
        await fail(http, 5)
        for _ in range(4):
            blocked = await http.post("/voice/mcp")
            waits.append(blocked.headers["retry-after"])
            await clock.advance(float(waits[-1]))
            assert await fail(http, 1) == [401], "the back-off is over: the app answers again"

    assert waits == ["1", "2", "4", "4"]
    assert backoffs(telemetry) == [1.0, 2.0, 4.0, 4.0, 4.0]


async def test_retry_after_is_the_time_left_rounded_up(gate: PreAuthGate, clock: FakeClock) -> None:
    async with browser(gate) as http:
        await fail(http, 5)
        await clock.advance(1.0)
        await fail(http, 1)  # the second back-off lasts two seconds
        await clock.advance(0.5)

        response = await http.post("/voice/mcp")

    assert response.headers["retry-after"] == "2"


async def test_403_answers_do_not_count_towards_the_back_off(gate: PreAuthGate) -> None:
    async with browser(gate) as http:
        wrong_mount = [
            (await http.post("/voice/mcp", headers=bearer(LAPTOP_KEY))).status_code
            for _ in range(20)
        ]

        response = await http.post("/voice/mcp")

    assert wrong_mount == [403] * 20
    assert response.status_code == 401, "answered by the app: nobody is backed off"


async def test_other_peers_are_unaffected(gate: PreAuthGate) -> None:
    async with browser(gate) as http:
        await fail(http, 5)
    async with browser(gate, peer=OTHER_PEER) as elsewhere:
        response = await elsewhere.post("/voice/mcp")

    assert response.status_code == 401


async def test_a_path_outside_the_mounts_is_never_backed_off(gate: PreAuthGate) -> None:
    async with browser(gate) as http:
        await fail(http, 5)

        probe = await http.get("/healthz")

    assert probe.status_code == 200, "a failing node cannot starve the liveness probe"


async def test_an_answer_that_arrives_during_a_back_off_neither_extends_nor_doubles_it(
    gate_over: GateFactory, telemetry: RecordingTelemetry
) -> None:
    gate = gate_over(ScriptedApp(status=401))  # even a valid key is answered 401 by this app
    async with browser(gate) as http:
        await fail(http, 5)

        straggler = await http.post("/voice/mcp", headers=bearer(KITCHEN_NODE_KEY))
        blocked = await http.post("/voice/mcp")

    assert straggler.status_code == 401
    assert blocked.headers["retry-after"] == "1"
    assert backoffs(telemetry) == [1.0]


async def test_a_peer_that_comes_straight_back_keeps_its_doubling(
    gate: PreAuthGate, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    async with browser(gate) as http:
        await fail(http, 5)
        await clock.advance(1.0 + SETTINGS.backoff_max_s - 0.5)  # quiet, but not for long enough
        await fail(http, 1)

    assert backoffs(telemetry) == [1.0, 2.0]


async def test_a_peer_is_forgotten_once_it_stayed_quiet_for_the_longest_back_off(
    gate: PreAuthGate, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    async with browser(gate) as http:
        await fail(http, 5)
        await clock.advance(1.0 + SETTINGS.backoff_max_s)

        assert await fail(http, 5) == [401] * 5, "it starts afresh: five more before a back-off"

    assert backoffs(telemetry) == [1.0, 1.0]


async def test_failures_short_of_a_back_off_are_forgotten_too(
    gate: PreAuthGate, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    async with browser(gate) as http:
        await fail(http, 4)
        await clock.advance(SETTINGS.backoff_max_s)
        await fail(http, 4)

    assert backoffs(telemetry) == []


async def test_the_table_of_failing_peers_is_bounded(
    gate: PreAuthGate, telemetry: RecordingTelemetry
) -> None:
    headers = [(b"host", HOST.encode())]
    for _ in range(4):
        await drive(gate, headers=headers, peer="192.0.2.1")
    for number in range(1024):
        await drive(gate, headers=headers, peer=f"2001:db8::{number:x}")

    await drive(gate, headers=headers, peer="192.0.2.1")

    assert backoffs(telemetry) == [], "its four failures were dropped to make room"


async def test_a_tracked_peer_on_a_full_table_keeps_its_count_and_displaces_nobody(
    gate: PreAuthGate, telemetry: RecordingTelemetry
) -> None:
    headers = [(b"host", HOST.encode())]
    tracked = ["192.0.2.1", "192.0.2.2"]
    for peer in tracked * 4:
        await drive(gate, headers=headers, peer=peer)
    for number in range(1022):
        await drive(gate, headers=headers, peer=f"2001:db8::{number:x}")

    for peer in tracked:  # the table is full, and both are in it
        await drive(gate, headers=headers, peer=peer)

    assert backoffs(telemetry) == [1.0, 1.0], "a fifth failure each: neither count was dropped"


async def test_a_connection_without_a_peer_address_is_backed_off_like_any_other(
    gate: PreAuthGate,
) -> None:
    headers = [(b"host", HOST.encode())]
    statuses = [(await drive(gate, headers=headers, peer=None)).status for _ in range(6)]

    assert statuses == [401] * 5 + [429]
