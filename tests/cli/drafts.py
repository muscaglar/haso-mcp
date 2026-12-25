"""What the tests of `haso-mcp init` share: running it, and reading what it wrote as a server does.

`switched_on` does what the drafts tell their owner to do: it deletes the `#` of the lines that
are switched off, and of nothing else.
"""

from __future__ import annotations

import re
from pathlib import Path
from textwrap import dedent, indent

import yaml

from haso_house.domain import ClientsDocument, HaConnectionId, HouseSnapshot, PolicyDocument
from haso_house.household import HouseholdConfig, parse_household
from haso_house.keys import parse_clients
from haso_house.policy import parse_policy
from haso_house.testing import FakeClock, FakeHouse
from haso_mcp.app import cli
from haso_mcp.config import load_yaml
from tests.cli.conftest import CommandLine

SWITCHED_OFF = re.compile(r"^#(?=[a-z]|  )", re.MULTILINE)
"""A `#` hard against a key, or against the indentation of a list."""

NEEDED = ("HASO_MCP_MODE", "HASO_MCP_HA_URL", "HASO_MCP_HA_TOKEN_FILE")
"""All that `init` is told of the server's settings: where Home Assistant is."""


async def drafted(haso: CommandLine, *argv: str) -> Path:
    """Run `init` into a new directory, with the least settings, and return the directory."""
    out = haso.root / "house"
    environ = {key: value for key, value in haso.environ().items() if key in NEEDED}
    ended = await haso("init", "--out", str(out), *argv, environ=environ)
    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
    return out


def with_a_key(text: str, printed: str) -> str:
    """The drafted clients.yaml with the line `keygen` printed, put where its own note shows it."""
    ((keys, line),) = re.findall(r"^    # ( *)keys:\n    # ( *)- sha256: ", text, re.MULTILINE)
    assert text.count("\n    keys: []\n") == 1, "the one line a set-up script replaces"
    placed = indent(dedent(printed), " " * (4 + len(line) - len(keys)))
    return text.replace("    keys: []\n", f"    keys:\n{placed}\n")


def switched_on(text: str) -> str:
    """The draft with every line of it switched on."""
    return SWITCHED_OFF.sub("", text)


def policy_of(text: str) -> PolicyDocument:
    return parse_policy(load_yaml(text.encode()))


def clients_of(text: str) -> ClientsDocument:
    return parse_clients(yaml.safe_load(text))


def household_of(text: str) -> HouseholdConfig:
    return parse_household(load_yaml(text.encode()))


def server_on(haso: CommandLine, out: Path) -> dict[str, str]:
    """The environment of a server that runs on the drafts, read from disk as it would."""
    haso.clients_from_file = haso.policy_from_file = True
    return {
        **haso.environ(),
        "HASO_MCP_POLICY_FILE": str(out / "policy.yaml"),
        "HASO_MCP_CLIENTS_FILE": str(out / "clients.yaml"),
        "HASO_MCP_HOUSEHOLD_FILE": str(out / "household.yaml"),
    }


async def reached(haso: CommandLine, out: Path) -> set[str]:
    """Every entity that `haso-mcp reach` lists for the drafts in `out`."""
    ended = await haso("reach", environ=server_on(haso, out))
    assert ended.code == cli.EXIT_OK
    return {line.split()[1] for line in ended.out.splitlines()}


def snapshot_of(house: FakeHouse) -> HouseSnapshot:
    """What a mirror of `house` would hold, for a test of a pure function of it."""
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=FakeClock().now(),
        connection_id=HaConnectionId("fake-connection-1"),
        generation=1,
    )
