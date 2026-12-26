"""The `haso-mcp` command: `serve`, `init`, `keygen`, three that evaluate, and four offline.

Exit codes: 0 clean (a `lint` warning does not change it), 1 `lint` or `policy-explain` found
something refused, 2 nothing could be evaluated or served. A `HasoError` is one line on standard
error; standard output holds the command's answer and nothing else (`reach` sums its list up for
the person at the terminal on standard error, so that the list itself stays comparable).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
from collections.abc import (
    AsyncGenerator,
    Callable,
    Coroutine,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, TextIO

from haso_house.audit import AUDIT_FILE, NoAuditLog, read_audit_since
from haso_house.clock import RandomIdSource, SystemClock
from haso_house.domain import (
    CallContext,
    Client,
    ClientId,
    ClientKind,
    DecisionOutcome,
    EntityLimits,
    EntryPoint,
    EnvelopeStatus,
    HasoError,
    HouseSnapshot,
    ReachEntry,
    RequestId,
    Scope,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.ha import NotifyActionsHa
from haso_house.insights import render_json, render_text, summarise
from haso_house.keys import KeyMemory, generate_key
from haso_house.policy import KeyAloneReach, own_rules, render_reach, request_caps
from haso_house.ports import Clock, IdSource, LogLevel, Telemetry
from haso_house.telemetry import (
    PrometheusMetrics,
    TelemetryFacade,
    build_tracer,
    configure_logging,
)
from haso_mcp.app.container import Container, Overrides
from haso_mcp.app.init_command import configure_init, init_command
from haso_mcp.app.key_commands import configure_keys, keys_command
from haso_mcp.app.lint import LintReport, counted
from haso_mcp.app.mirroring import mirrored
from haso_mcp.app.scene_commands import configure_scenes, scenes_command
from haso_mcp.app.word_commands import configure_forget_words, forget_words_command
from haso_mcp.arguments import parse_policy_explain
from haso_mcp.config import ConfigError, Settings, load_settings, report_config_error

EXIT_OK = 0
EXIT_FINDINGS = 1
"""`lint` found an error, or `policy-explain` named a request or a client that is turned away."""
EXIT_UNUSABLE = 2
"""Nothing could be evaluated or served: bad configuration, a crashed service, no house."""

_CLI_OPERATOR = Client(
    ClientId("haso-mcp-cli"), ClientKind.OPERATOR, frozenset({Scope.OPERATOR_READ})
)
"""Who `policy-explain` asks as. It needs no key: whoever runs the command can already read every
file the server can."""


@dataclass(frozen=True, slots=True)
class _Call:
    """One invocation: its parsed arguments, and the outside world the command may touch."""

    args: argparse.Namespace
    overrides: Overrides
    environ: Mapping[str, str]
    out: TextIO
    err: TextIO

    @property
    def clock(self) -> Clock:
        return self.overrides.clock or SystemClock()

    @property
    def ids(self) -> IdSource:
        return self.overrides.ids or RandomIdSource()

    @property
    def telemetry(self) -> Telemetry:
        return self.overrides.telemetry or _start_up_telemetry()

    def settings(self, defaults: Mapping[str, Path] = MappingProxyType({})) -> Settings:
        """The validated settings; `defaults` for keys that nobody gave. Raises `ConfigError`."""
        return load_settings(self.args.config, self.environ, defaults)

    def evaluating(self, settings: Settings) -> Container:
        """The server's own wiring for a command that only evaluates, which leaves no record.

        The server runs beside it on the same `data_dir`, and its audit trail says what the
        HOUSE did: a `clients_loaded` there is how an owner proves that a revocation took effect.
        Nor does a file somebody only looks at take a key out.
        """
        alone = replace(self.overrides, audit=NoAuditLog(), key_memory=KeyMemory(self.clock))
        return Container(settings, alone)


_Command = Callable[[_Call], Coroutine[Any, Any, int]]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `haso-mcp` command and return its exit code: the console script's entry point."""
    return asyncio.run(run(parse(argv), Overrides(), os.environ, sys.stdout, sys.stderr))


async def run(
    args: argparse.Namespace,
    overrides: Overrides,
    environ: Mapping[str, str],
    out: TextIO,
    err: TextIO,
) -> int:
    """Carry out one parsed command, in the real world or against the doubles in `overrides`."""
    command: _Command = args.command
    try:
        return await command(_Call(args, overrides, environ, out, err))
    except HasoError as error:  # raised on purpose, worded to be shown, and never quoting a value
        if isinstance(error, ConfigError):
            report_config_error(error, overrides.telemetry or _start_up_telemetry())
        err.write(f"haso-mcp: {error}\n")
        return EXIT_UNUSABLE


def _start_up_telemetry() -> Telemetry:
    """The log for a `config.invalid` that no container lived to write, on the default settings."""
    logger = configure_logging(log_format="json", level=LogLevel.INFO)
    tracer = build_tracer(service_name="haso-mcp", otlp_endpoint=None)
    return TelemetryFacade(logger, tracer, PrometheusMetrics())


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse a command line (None: the process's own). A usage error is argparse's exit 2."""
    parser = argparse.ArgumentParser(
        prog="haso-mcp", description="A policy-enforcing MCP server in front of Home Assistant."
    )
    parser.add_argument("--config", type=Path, help="the YAML settings file (optional)")
    commands = parser.add_subparsers(dest="name", required=True, metavar="COMMAND")
    described: tuple[tuple[str, _Command, str], ...] = (
        ("serve", _serve, "run the server: one worker, loopback only; SIGHUP re-reads clients"),
        ("init", init_command, "read the house and write three drafts to a NEW directory"),
        ("keygen", _keygen, "print a new key ONCE, with the hash to store; nothing is written"),
        ("reach", _reach, "print every entity and routine each key can move with NO witness"),
        ("lint", _lint, "report references that do not resolve (exit 1); warn of wide reach"),
        ("policy-explain", _policy_explain, "say what policy would answer, and why"),
        ("insights", _insights, "sum up the audit log: asked, refused, missed, witnessed"),
        (
            "keys",
            keys_command,
            "which clients.yaml is in force; the keys taken out, to give one back",
        ),
        ("forget-words", forget_words_command, "take what some clients said out of the audit log"),
        ("scenes", scenes_command, "list or delete the agent scenes, offline: `scenes list`"),
    )
    for name, command, summary in described:
        commands.add_parser(name, help=summary).set_defaults(command=command)
    explain = commands.choices["policy-explain"]
    explain.add_argument("--client", required=True, help="the client id to evaluate as")
    asked = explain.add_mutually_exclusive_group(required=True)
    asked.add_argument("--utterance", help="a sentence, planned by the fast path first")
    asked.add_argument("--action", type=json.loads, help="JSON: action, targets, value?, light?")
    insights = commands.choices["insights"]
    insights.add_argument("--since", type=_age, default="7d", help="how far back: 7d, 36h")
    insights.add_argument("--json", action="store_true", help="the same report as JSON")
    configure_scenes(commands.choices["scenes"])
    configure_init(commands.choices["init"])
    configure_keys(commands.choices["keys"])
    configure_forget_words(commands.choices["forget-words"])
    return parser.parse_args(argv)


def _age(written: str) -> timedelta:
    match = re.fullmatch(r"([1-9][0-9]{0,3})([dh])", written)
    if match is None:
        raise argparse.ArgumentTypeError("write an age as days or hours: 7d, 36h")
    return timedelta(**{{"d": "days", "h": "hours"}[match[2]]: int(match[1])})


# ------------------------------------------------------------------------------------ the commands


async def _serve(call: _Call) -> int:
    """Serve until a signal ends it. `Container.run` owns the one worker and the SIGHUP reload."""
    await Container(call.settings(), call.overrides).run()
    return EXIT_OK


async def _keygen(call: _Call) -> int:
    key, stored = generate_key()
    call.out.write(
        "A new API key, shown once and stored nowhere. Give it to the client:\n"
        f"  {key}\n"
        "Its line under that client's `keys:` in clients.yaml:\n"
        f'  - sha256: "{stored}"\n'
    )
    return EXIT_OK


async def _reach(call: _Call) -> int:
    container = call.evaluating(call.settings())
    async with _mirrored(container, call.clock) as snapshot:
        clients = container.clients.everyone()
        entries = KeyAloneReach(container.explainer, call.ids).generate(
            clients, container.policy, snapshot
        )
        call.out.write(render_reach(entries))
    # Last, below the link's closing log lines, where the person at the terminal is looking.
    summary = _reach_summary(clients, entries, container.policy.limits)
    call.err.writelines(f"{line}\n" for line in summary)
    return EXIT_OK


def _reach_summary(
    clients: Sequence[Client], entries: Sequence[ReachEntry], limits: EntityLimits
) -> Iterator[str]:
    """One line per client: how much of the house its key alone gets to, and how much AT ONCE."""
    for client in clients:
        mine = [entry for entry in entries if entry.client_id == client.client_id]
        entities = counted(len({entry.entity_id for entry in mine}), "entity", "entities")
        services = counted(len({entry.service for entry in mine}), "service")
        line = f"{client.client_id}: with no witness it reaches {entities} through {services}"
        at_once = f", {request_caps(client, limits)}" if mine else ""
        rules = own_rules(client)
        yield f"{line}{at_once}; {rules}" if rules else f"{line}{at_once}"


async def _policy_explain(call: _Call) -> int:
    args = call.args
    given = {"client": args.client, "utterance": args.utterance, "action": args.action}
    request = parse_policy_explain({k: v for k, v in given.items() if v is not None})
    ctx = CallContext(
        RequestId(call.ids.new_id()),
        _CLI_OPERATOR,
        EntryPoint.POLICY_EXPLAIN,
        TurnClaims.untrusted(),  # an operator call carries no turn
    )
    container = call.evaluating(call.settings())
    async with _mirrored(container, call.clock):  # the use case takes its own snapshot
        envelope = await container.explain.explain(ctx, request)
        call.out.write(json.dumps(envelope.to_wire(), indent=2, sort_keys=True) + "\n")
        return _explained_exit(envelope)


def _explained_exit(envelope: ToolEnvelope) -> int:
    """0 only when the client would be let in and policy would not refuse what it asked for."""
    if envelope.status is EnvelopeStatus.UNAVAILABLE:
        return EXIT_UNUSABLE
    detail = envelope.detail or {}
    allowed = (
        envelope.status is EnvelopeStatus.OK
        and detail.get("outcome") != DecisionOutcome.REFUSED.value
        # Policy knows nothing of suspension or scopes: "approved" for a key that is answered 403.
        and detail.get("admission") is None
    )
    return EXIT_OK if allowed else EXIT_FINDINGS


async def _lint(call: _Call) -> int:
    settings = call.settings()
    container = call.evaluating(settings)
    async with _mirrored(container, call.clock) as snapshot:
        household = container.household
        listed = household is not None and household.config.phones is not None
        phones = await NotifyActionsHa(container.link).names() if listed else None
        report = LintReport.of(
            settings,
            container.clients.everyone(),
            container.policy,
            household,
            container.house,
            snapshot,
            phones,
        )
        call.out.writelines(f"{line}\n" for line in report.lines())
        return EXIT_FINDINGS if report.errors else EXIT_OK


async def _insights(call: _Call) -> int:
    """Offline: it reads the audit files in `data_dir` and asks Home Assistant nothing."""
    until = call.clock.now()
    since = until - call.args.since
    path = call.settings().data_dir / AUDIT_FILE
    read = read_audit_since(path, since)
    if not read.records:  # a wrong `data_dir` must not read like a quiet week
        call.err.write(f"haso-mcp: no audit record since {since:%Y-%m-%d %H:%M} UTC in {path}\n")
    report = summarise(read.records, since=since, until=until, unreadable=read.unreadable)
    call.out.write(render_json(report) if call.args.json else render_text(report))
    return EXIT_OK


# --------------------------------------------------------------- the house, for as long as it takes


@contextlib.asynccontextmanager
async def _mirrored(container: Container, clock: Clock) -> AsyncGenerator[HouseSnapshot]:
    """Load the clients and mirror the house while the block runs; lend its first full snapshot.

    Raises:
        KeySourceError: clients.yaml cannot be loaded.
        BackgroundServiceError: The link or the mirror ended on its own.
        HouseUnavailableError: No complete load of the house within `SYNC_LIMIT_S`.
    """
    await container.clients.reload()  # the registry alone: a reload on record is the server's
    async with mirrored(container.link, container.house, container.mirror, clock) as snapshot:
        yield snapshot
