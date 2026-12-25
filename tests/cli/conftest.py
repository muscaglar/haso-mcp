"""The command line over Elm Cottage: every double injected through `Overrides`, time virtual.

A command runs as a task while the test moves the fake clock, because an evaluating command
waits (on that clock) for the mirror's first load of the house.
"""

from __future__ import annotations

import asyncio
import io
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from haso_house.domain import ClientsDocument, PolicyDocument
from haso_house.ha import WsTransport
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    FakeHouse,
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
    RecordingTelemetry,
    SequentialIdSource,
    elm_clients,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app import cli
from haso_mcp.app.container import Overrides, Serve


@dataclass(frozen=True, slots=True)
class Ended:
    """How a command ended: its exit code, and what it wrote to each stream."""

    code: int
    out: str
    err: str


@dataclass(slots=True)
class CommandLine:
    """Runs `haso-mcp` commands against Elm Cottage. Change a double BEFORE running a command."""

    root: Path
    clock: FakeClock = field(default_factory=FakeClock)
    clients: ClientsDocument = field(default_factory=elm_clients)
    policy: PolicyDocument = field(default_factory=elm_policy)
    serve: Serve | None = None
    clients_from_file: bool = False
    """True leaves the key source to production: `root / "clients.yaml"` is read for real."""
    policy_from_file: bool = False
    """The same for `root / "policy.yaml"`."""
    transport: WsTransport | None = None
    """Given, the REAL link runs over it, built and started as production does, not `link`."""
    telemetry: RecordingTelemetry = field(default_factory=RecordingTelemetry)
    audit: InMemoryAuditSink = field(default_factory=InMemoryAuditSink)
    """The SERVER's audit trail, kept so that a test can see what a command left in it."""
    audit_from_file: bool = False
    """True leaves the audit trail to production: `root / "audit.jsonl"` is written for real."""
    house: FakeHouse = field(init=False)
    link: FakeHaLink = field(init=False)
    key_source: InMemoryKeySource = field(init=False)

    def __post_init__(self) -> None:
        self.house = elm_cottage(self.clock)
        self.link = FakeHaLink(self.house, self.clock)
        self.key_source = InMemoryKeySource(self.clients)

    def environ(self) -> dict[str, str]:
        """Valid settings, as variables. Nothing under `root` is read: every double is injected."""
        return {
            "HASO_MCP_MODE": "standalone",
            "HASO_MCP_HA_URL": "wss://homeassistant.invalid/api/websocket",
            "HASO_MCP_HA_TOKEN_FILE": str(self.root / "ha-token"),
            "HASO_MCP_POLICY_FILE": str(self.root / "policy.yaml"),
            "HASO_MCP_CLIENTS_FILE": str(self.root / "clients.yaml"),
            "HASO_MCP_DATA_DIR": str(self.root),
            "HASO_MCP_BIND_PORT": "8899",
        }

    def overrides(self) -> Overrides:
        self.key_source.replace(self.clients)
        if self.transport is not None:  # the real link reads its credential, as it does at home
            token_file = self.root / "ha-token"
            token_file.write_text("elm-cottage-test-token\n", encoding="utf-8")
            token_file.chmod(0o600)
        return Overrides(
            ha_link=None if self.transport is not None else self.link,
            transport=self.transport,
            clock=self.clock,
            ids=SequentialIdSource(),
            telemetry=self.telemetry,
            audit=None if self.audit_from_file else self.audit,
            outbox_store=InMemoryOutboxStore(),
            key_source=None if self.clients_from_file else self.key_source,
            policy=None if self.policy_from_file else self.policy,
            serve=self.serve,
        )

    async def __call__(
        self, *argv: str, environ: dict[str, str] | None = None, passing_s: float = 1.0
    ) -> Ended:
        """Run one command to its end, while `passing_s` virtual seconds pass."""
        out, err = io.StringIO(), io.StringIO()
        settings = self.environ() if environ is None else environ
        running = asyncio.ensure_future(
            cli.run(cli.parse(argv), self.overrides(), settings, out, err)
        )
        await self.clock.advance(passing_s)
        code = await asyncio.wait_for(running, 5.0)  # real time: a stuck command fails the test
        left = [task.get_name() for task in asyncio.all_tasks() if _is_a_service(task)]
        assert not left, "however it ended, a command stops every service it started"
        assert self.clock.sleepers == 0
        return Ended(code, out.getvalue(), err.getvalue())


def _is_a_service(task: asyncio.Task[object]) -> bool:
    return task.get_name().startswith("haso-")  # how `BackgroundServices` names its tasks


@pytest.fixture
def haso(tmp_path: Path) -> CommandLine:
    return CommandLine(tmp_path)


@pytest.fixture
def run_by_root(haso: CommandLine, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The command is run by root, and the server's directory belongs to another user.

    A test run by root owns its directory, so it is given away, and taken back at the end: where
    root was denied its way past permissions, nobody could delete it any more.
    """
    real_root = os.geteuid() == 0
    if real_root:
        haso.root.chmod(0o777)
        os.chown(haso.root, 65534, 65534)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    yield
    if real_root:
        os.chown(haso.root, 0, 0)
