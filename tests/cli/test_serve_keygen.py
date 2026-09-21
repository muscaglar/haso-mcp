"""`serve`, `keygen`, and what every command does with a configuration it cannot use."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
import yaml
from starlette.types import ASGIApp, Message

from haso_house.domain import key_hash
from haso_house.ports import LogEvent
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine


class LifespanServer:
    """What uvicorn does with an app, minus the socket: start it, serve until told, shut it down.

    `tests/app` has one that serves until cancelled. Test packages do not import each other, and
    this one can be TOLD to stop, which is how `serve` is seen to end with exit 0.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stop = asyncio.Event()

    async def __call__(self, app: ASGIApp) -> None:
        inbox: asyncio.Queue[Message] = asyncio.Queue()
        inbox.put_nowait({"type": "lifespan.startup"})
        scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
        lifespan = asyncio.ensure_future(app(scope, inbox.get, self._sent))
        try:
            await self.stop.wait()
        finally:
            inbox.put_nowait({"type": "lifespan.shutdown"})
            await lifespan

    async def _sent(self, message: Message) -> None:
        if message["type"] == "lifespan.startup.complete":
            self.started.set()


# ------------------------------------------------------------------------------------------ serve


async def test_serve_gives_uvicorn_one_worker_on_the_loopback_address_of_the_settings(
    haso: CommandLine, monkeypatch: pytest.MonkeyPatch
) -> None:
    configs: list[uvicorn.Config] = []

    async def not_serving(server: uvicorn.Server, sockets: object = None) -> None:
        configs.append(server.config)  # the Config is complete here, and no socket is bound

    monkeypatch.setattr(uvicorn.Server, "serve", not_serving)

    ended = await haso("serve")  # `serve` is not overridden: this is the production path

    (config,) = configs
    assert ended.code == cli.EXIT_OK
    assert (config.workers, config.host, config.port) == (1, "127.0.0.1", 8899)


async def test_a_hangup_signal_under_serve_reloads_the_clients_file(haso: CommandLine) -> None:
    haso.serve = server = LifespanServer()
    out = io.StringIO()
    serving = asyncio.ensure_future(
        cli.run(cli.parse(["serve"]), haso.overrides(), haso.environ(), out, out)
    )
    await asyncio.wait_for(server.started.wait(), 5.0)
    loads = haso.key_source.loads

    os.kill(os.getpid(), signal.SIGHUP)
    await haso.clock.settle()

    assert haso.key_source.loads == loads + 1
    server.stop.set()
    assert await asyncio.wait_for(serving, 5.0) == cli.EXIT_OK


# ----------------------------------------------------------------------------------------- keygen


def test_keygen_prints_a_fresh_key_once_with_its_hash_and_leaves_nothing_behind(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.DEBUG)

    shown: list[str] = []
    for _ in range(2):
        assert cli.main(["keygen"]) == cli.EXIT_OK  # with no configuration whatsoever
        printed = capsys.readouterr()
        _, key_line, _, hash_line = printed.out.splitlines()
        key = key_line.strip()
        assert printed.out.count(key) == 1
        assert yaml.safe_load(hash_line) == [{"sha256": key_hash(key)}]  # ready for clients.yaml
        assert key not in printed.err + caplog.text
        shown.append(key)

    assert shown[0] != shown[1]
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------------- a configuration error


@pytest.mark.parametrize(
    "argv",
    [
        ("serve",),
        ("reach",),
        ("lint",),
        ("policy-explain", "--client", "kitchen-node", "--utterance", "lights on"),
    ],
)
async def test_every_command_answers_a_configuration_error_with_one_line_and_exit_2(
    haso: CommandLine, argv: tuple[str, ...]
) -> None:
    ended = await haso(*argv, environ={"HASO_MCP_MODE": "standalone"})  # and nothing it needs

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: environment HASO_MCP_")
    assert ended.err.count("\n") == 1
    assert "Traceback" not in ended.err
    (event,) = haso.telemetry.events_named(LogEvent.CONFIG_INVALID)
    assert event.fields == {"source": "environment", "error_type": "ValidationError"}


@pytest.fixture
def root_logger_handed_back() -> Iterator[None]:
    """`configure_logging` owns the root logger; hand it back to pytest afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level


@pytest.mark.usefixtures("root_logger_handed_back")
def test_with_no_container_to_log_it_a_configuration_error_is_still_config_invalid_in_the_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in [name for name in os.environ if name.startswith("HASO_MCP_")]:
        monkeypatch.delenv(name)

    assert cli.main(["serve"]) == cli.EXIT_UNUSABLE  # the production path: nothing is injected

    logged, shown = capsys.readouterr().err.splitlines()
    line = json.loads(logged)
    assert (line["event"], line["source"]) == ("config.invalid", "environment")
    assert shown.startswith("haso-mcp: environment HASO_MCP_")


async def test_the_settings_file_named_by_config_is_read(haso: CommandLine) -> None:
    settings_file = haso.root / "settings.yaml"
    named = {
        name.removeprefix("HASO_MCP_").lower(): value for name, value in haso.environ().items()
    }
    settings_file.write_text(yaml.safe_dump(named), encoding="utf-8")

    ended = await haso("--config", str(settings_file), "lint", environ={})

    assert (ended.code, ended.err) == (cli.EXIT_OK, "")
