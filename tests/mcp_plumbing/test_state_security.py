"""The seal on a confirmation state: 70 seconds, bound to the client, under a rotating key ring.

What a refused state is REPORTED as is in test_state_boundary.py; here the seal itself is held
to its rules, through the boundary a server installs.
"""

from __future__ import annotations

from types import SimpleNamespace

import mcp.server.request_state
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from haso_house.domain.challenges import STATE_SEAL_TTL_S
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_mcp.confirmation import state_boundary, state_security
from tests.mcp_plumbing.state_rounds import KEY, OTHER_KEY, PLAINTEXT, Rounds, as_client


def assert_refused(refusal: pytest.ExceptionInfo[MCPError]) -> None:
    assert refusal.value.code == types.INVALID_PARAMS
    assert refusal.value.message == "Invalid or expired requestState"
    assert refusal.value.data == {"reason": "invalid_request_state"}


def test_the_seal_lives_seventy_seconds_and_stays_bound_to_the_client() -> None:
    for security in (state_security(keys=[KEY]), state_security()):
        assert security.ttl == STATE_SEAL_TTL_S == 70.0
        assert security.bind_principal is not None
        assert security.audience is None, "the boundary supplies the server's own name"


def test_the_policys_codec_round_trips() -> None:
    codec = state_security(keys=[KEY]).codec

    assert codec.unseal(codec.seal(b"payload")) == b"payload"


async def test_a_state_is_sealed_on_the_way_out_and_read_back_on_the_way_in() -> None:
    telemetry = RecordingTelemetry()
    rounds = Rounds(telemetry)

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        result = await rounds.retry(sealed)

    assert sealed.startswith("v1.") and "challenge" not in sealed
    assert rounds.seen == [PLAINTEXT]
    assert result == types.CallToolResult(content=[])
    assert telemetry.events == [] and telemetry.metrics == []


async def test_every_round_is_sealed_afresh_and_an_older_state_stays_valid() -> None:
    # A witness poll is answered with a fresh state; the client may still hold the older one.
    rounds = Rounds(RecordingTelemetry())

    with as_client("kitchen-node"):
        first, second = await rounds.first(), await rounds.first()
        await rounds.retry(first)
        await rounds.retry(second)

    assert first != second
    assert rounds.seen == [PLAINTEXT, PLAINTEXT]


async def test_the_seal_runs_out_after_seventy_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SDK reads the wall clock itself. Only ITS view of the clock is moved: the process-wide
    # `time.time` stays real for everything else that runs during this test.
    now = [1_800_000_000.0]
    monkeypatch.setattr(mcp.server.request_state, "time", SimpleNamespace(time=lambda: now[0]))
    rounds = Rounds(RecordingTelemetry())

    with as_client("kitchen-node"):
        sealed = await rounds.first()
        now[0] += STATE_SEAL_TTL_S - 1
        await rounds.retry(sealed)
        now[0] += 2
        with pytest.raises(MCPError) as refusal:
            await rounds.retry(sealed)

    assert_refused(refusal)
    assert rounds.seen == [PLAINTEXT], "accepted at 69 seconds, refused at 71"


async def test_a_key_ring_keeps_states_alive_across_a_rotation() -> None:
    with as_client("kitchen-node"):
        sealed_before = await Rounds(RecordingTelemetry(), keys=[KEY]).first()
        after = Rounds(RecordingTelemetry(), keys=[OTHER_KEY, KEY])
        await after.retry(sealed_before)

    assert after.seen == [PLAINTEXT]


async def test_without_configured_keys_each_process_seals_under_its_own() -> None:
    one = Rounds(RecordingTelemetry(), ephemeral=True)
    other = Rounds(RecordingTelemetry(), ephemeral=True)

    with as_client("kitchen-node"):
        sealed = await one.first()
        await one.retry(sealed)
        with pytest.raises(MCPError) as refusal:
            await other.retry(sealed)

    assert_refused(refusal)
    assert (one.seen, other.seen) == ([PLAINTEXT], [])


@pytest.mark.parametrize("keys", [[], ["too-short"], [KEY, KEY]], ids=["none", "short", "twice"])
def test_a_key_ring_the_sdk_refuses_fails_at_start_up(keys: list[str]) -> None:
    with pytest.raises(ValueError, match="key"):
        state_security(keys=keys)
    with pytest.raises(ValueError, match="key"):
        state_boundary(RecordingTelemetry(), audience="haso-voice", keys=keys)
