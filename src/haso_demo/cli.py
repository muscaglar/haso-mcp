"""The `haso-mcp-demo` command: Elm Cottage, a fictional house, behind the real server.

`haso-mcp-demo tour` walks through the rules in a few seconds and needs nothing else.
`haso-mcp-demo serve` serves the house on 127.0.0.1 for an MCP client of your own.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from haso_demo.cottage import DEMO_KEYS, DemoCottage, demo_settings
from haso_demo.tour import Tour
from haso_house.clock import SystemClock
from haso_house.ports import LogLevel
from haso_mcp.app.container import Serve

_TRY = """
Elm Cottage is served at http://127.0.0.1:{port}. Nothing here is a real house.

Keys (test fixtures of Elm Cottage; they open nothing anywhere else):
{keys}

Point an MCP client (protocol 2026-07-28, streamable HTTP) at a mount, with the header
  Authorization: Bearer <key>
Every read works from any client: find, query, weather, location. To ACT, a client must also
send the turn claims a voice node sends (docs/CONTRACTS.md section 2); `haso-mcp-demo tour`
shows them. A WITNESS action cannot be confirmed here: nobody can press Elm Cottage's button.

The audit trail is written to {data_dir}. Stop with Ctrl-C.
"""


def main(argv: Sequence[str] | None = None, *, serve: Serve | None = None) -> int:
    """Run the demo command; returns the exit status. `serve` replaces uvicorn in tests."""
    args = _parse(argv)
    with contextlib.suppress(KeyboardInterrupt):
        if args.command == "tour":
            asyncio.run(Tour(sys.stdout).run())
        else:
            asyncio.run(_serve(args.port, args.log_level, sys.stdout, serve))
    return 0


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="haso-mcp-demo", description="Elm Cottage, a fictional house, behind the real server."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tour", help="walk through the rules in a few seconds")
    served = commands.add_parser("serve", help="serve Elm Cottage for an MCP client of your own")
    served.add_argument("--port", type=int, default=8765, help="the port on 127.0.0.1 (8765)")
    served.add_argument(
        "--log-level",
        type=LogLevel,
        choices=list(LogLevel),
        default=LogLevel.WARNING,
        help="what the server logs to standard error (warning)",
    )
    return parser.parse_args(argv)


async def _serve(port: int, log_level: LogLevel, out: TextIO, serve: Serve | None) -> None:
    """Serve until interrupted, with the audit trail in a fresh temporary directory."""
    with tempfile.TemporaryDirectory(prefix="haso-demo-") as data_dir:
        settings = demo_settings(Path(data_dir), port=port, log_level=log_level)
        cottage = DemoCottage.build(settings, SystemClock(), serve=serve)
        keys = "\n".join(f"  {k.client:13} {k.mount:14} {k.key}\n    {k.about}" for k in DEMO_KEYS)
        out.write(_TRY.format(port=port, keys=keys, data_dir=data_dir))
        out.flush()
        await cottage.container.run()
