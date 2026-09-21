"""`build_voice_server` and `build_operator_server`: what the composition root may rely on."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest
from mcp import Client, types

from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.envelope import ToolEnvelope
from haso_house.testing.elm_cottage import elm_clients
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.recording_guard import RecordingCallGuard
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_clients import StaticClientDirectory
from haso_mcp.voice_server import SERVER_NAME, BusOutboxCue, VoiceServices, build_voice_server
from tests.mcp_servers.harness import LIGHT_ON, Mounts, as_client
from tests.mcp_servers.stubs import (
    Script,
    StubControl,
    StubFastPath,
    StubNode,
    StubReads,
    fits_the_ports,
    pending,
)


def _services(script: Script) -> VoiceServices:
    clock = FakeClock()
    return VoiceServices(
        control=StubControl(script),
        fast_path=StubFastPath(script),
        reads=StubReads(script),
        node=StubNode(script),
        guard=RecordingCallGuard(),
        clients=StaticClientDirectory(elm_clients(), clock),
    )


def test_the_stubs_of_this_package_are_what_the_driving_ports_ask_for() -> None:
    fits_the_ports(Script())


def test_the_two_servers_have_their_own_names_and_this_projects_version() -> None:
    mounts = Mounts()

    assert (mounts.voice.name, mounts.operator.name) == (SERVER_NAME, "haso-operator")
    assert mounts.voice.version == mounts.operator.version == "0.1.0"


async def test_without_a_key_ring_states_are_sealed_with_a_key_made_for_this_process() -> None:
    script = Script()
    server = build_voice_server(
        _services(script),
        FakeClock(),
        SequentialIdSource(),
        RecordingTelemetry(),
        cue=BusOutboxCue(),
    )
    script.replies["act"] = pending(ConfirmationKind.SOFT)

    async with Client(server) as client:
        with as_client("kitchen-node"):
            first = await client.session.call_tool("act", LIGHT_ON, allow_input_required=True)
            assert isinstance(first, types.InputRequiredResult)
            script.replies["act"] = ToolEnvelope.ok()
            final = await client.session.call_tool(
                "act", LIGHT_ON, request_state=first.request_state
            )

    assert final.structured_content == ToolEnvelope.ok().to_wire()


@pytest.mark.parametrize("ring", [[], ["too-short"]])
def test_a_key_ring_the_sdk_refuses_fails_the_build_and_not_the_first_call(
    ring: list[str],
) -> None:
    with pytest.raises(ValueError):
        build_voice_server(
            _services(Script()),
            FakeClock(),
            SequentialIdSource(),
            RecordingTelemetry(),
            cue=BusOutboxCue(),
            state_keys=ring,
        )


def test_a_voice_server_cannot_be_built_without_the_cue_it_serves() -> None:
    # A server with a cue of its own would acknowledge streams nobody ever cues or closes.
    build = cast("Callable[..., object]", build_voice_server)

    with pytest.raises(TypeError):
        build(_services(Script()), FakeClock(), SequentialIdSource(), RecordingTelemetry())


def test_building_twice_gives_two_independent_servers() -> None:
    first, second = Mounts(), Mounts()

    assert first.voice is not second.voice
    assert first.operator is not second.operator
    assert first.voice.middleware[-1] is not second.voice.middleware[-1]
