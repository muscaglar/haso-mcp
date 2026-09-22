"""The likeliest first-hour failure: a token Home Assistant refuses, or an address nobody answers.

The REAL link runs over the scripted transport, built and started by the container as it is in
production, so what the last line says is what the link itself found out.
"""

from __future__ import annotations

import asyncio
import io

import pytest

from haso_house.domain import LinkDownReason
from haso_house.testing import FakeHaLink
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine
from tests.ha_link.scripted_transport import ScriptedTransport


@pytest.mark.parametrize("command", ["lint", "reach"])
async def test_a_refused_token_is_said_at_once_and_names_the_setting_to_mend(
    haso: CommandLine, command: str
) -> None:
    haso.transport = home_assistant = ScriptedTransport()
    home_assistant.reject_auth()

    # The link tries a refused token again after a minute: no 30 s of waiting could have helped.
    ended = await haso(command, passing_s=2.0)

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: Home Assistant refused the token")
    assert "ha_token_file" in ended.err
    assert ended.err.count("\n") == 1
    assert "elm-cottage-test-token" not in ended.err


async def test_an_address_nobody_answers_is_given_its_time_and_then_named_as_the_cause(
    haso: CommandLine,
) -> None:
    haso.transport = home_assistant = ScriptedTransport()
    home_assistant.refuse_connections(1000)

    ended = await haso("lint", passing_s=cli.SYNC_LIMIT_S + 1.0)

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: Home Assistant gave no complete picture of the house")
    assert "transport_error" in ended.err and "ha_url" in ended.err
    assert ended.err.count("\n") == 1
    assert "homeassistant.invalid" not in ended.err, "a message names the setting, never its value"


async def test_a_link_that_drops_and_is_back_in_time_still_gets_its_answer(
    haso: CommandLine,
) -> None:
    haso.link = FakeHaLink(haso.house, haso.clock, connected=False)
    out, err = io.StringIO(), io.StringIO()
    running = asyncio.ensure_future(
        cli.run(cli.parse(["lint"]), haso.overrides(), haso.environ(), out, err)
    )

    await haso.clock.advance(1.0)
    haso.link.disconnect(LinkDownReason.TRANSPORT_ERROR)
    await haso.clock.advance(1.0)
    haso.link.reconnect()
    await haso.clock.advance(1.0)

    assert await asyncio.wait_for(running, 5.0) == cli.EXIT_OK
    assert out.getvalue().splitlines()[-1].startswith("no problems found: ")
