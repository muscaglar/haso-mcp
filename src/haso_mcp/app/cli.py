"""The `haso-mcp` command: `serve`, `keygen`, and three commands that evaluate and cannot act.

    haso-mcp [--config FILE] serve | keygen | reach | lint
    haso-mcp [--config FILE] policy-explain --client ID (--utterance TEXT | --action JSON)

Settings come from `HASO_MCP_*` variables, over the optional settings FILE (docs/CONTRACTS.md
section 10). `keygen` needs no settings at all: it prints a key once and stores nothing.

`policy-explain`, `reach` and `lint` build the same container as `serve` and borrow only what
reads and describes: the policy, the clients, the mirror of the house, the policy explainer and
the explain use case. They serve nothing, start no watcher and hold no executor, so they cannot
change the house. `--action` takes exactly what the operator tool `policy_explain` takes, and
the answer is printed as that tool would give it.

Exit codes:

- 0: clean. A `lint` WARNING never changes the exit code: a cover with no device class is refused
  already, so the line is advice and not a fault.
- 1: `lint` found a reference that does not resolve, or `policy-explain` was answered with a
  refusal or a miss, or named a client that is turned away at the door (suspended, no scope).
- 2: the configuration or a file cannot be used, a background service ended on its own, or Home
  Assistant cannot be reached.

A failure this project raises on purpose is ONE line on standard error, never a traceback; a
`ConfigError` is the `config.invalid` log event first. Logs go to standard error as well, so
standard output holds the command's answer and nothing else.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator, Mapping, Sequence
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any, TextIO

from haso_house.clock import SystemClock
from haso_house.domain import (
    CallContext,
    Client,
    ClientId,
    ClientKind,
    DecisionOutcome,
    EntityRef,
    EntryPoint,
    EnvelopeStatus,
    HasoError,
    HouseSnapshot,
    PolicyDocument,
    RequestId,
    Scope,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.identifiers import RandomIdSource
from haso_house.keys import generate_key
from haso_house.policy import KeyAloneReach, render_reach
from haso_house.ports import (
    Clock,
    HouseUnavailableError,
    IdSource,
    LogLevel,
    Telemetry,
    wait_at_most,
)
from haso_house.telemetry import (
    PrometheusMetrics,
    TelemetryFacade,
    build_tracer,
    configure_logging,
)
from haso_mcp.app.container import Container, Overrides
from haso_mcp.arguments import parse_policy_explain
from haso_mcp.asgi import BackgroundServices
from haso_mcp.config import ConfigError, Settings, load_settings, report_config_error

EXIT_OK = 0
EXIT_FINDINGS = 1
"""`lint` found an error, or `policy-explain` named a request or a client that is turned away."""
EXIT_UNUSABLE = 2
"""Nothing could be evaluated or served: the module docstring lists why."""

SYNC_LIMIT_S = 30.0
"""How long an evaluating command waits for the first complete load of the house."""

_SYNC_POLL_S = 0.1

_CLI_OPERATOR = Client(
    ClientId("haso-mcp-cli"), ClientKind.OPERATOR, frozenset({Scope.OPERATOR_READ})
)
"""Who `policy-explain` asks as, in the audit trail too. Whoever runs this command can already
read every file the server can, so it needs no key of its own."""


@dataclass(frozen=True, slots=True)
class _Call:
    """One invocation: its parsed arguments, and the outside world the command may touch."""

    args: argparse.Namespace
    overrides: Overrides
    environ: Mapping[str, str]
    out: TextIO

    @property
    def clock(self) -> Clock:
        return self.overrides.clock or SystemClock()

    @property
    def ids(self) -> IdSource:
        return self.overrides.ids or RandomIdSource()

    def settings(self) -> Settings:
        """The validated settings. Raises `ConfigError`."""
        return load_settings(self.args.config, self.environ)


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
        return await command(_Call(args, overrides, environ, out))
    except HasoError as error:  # raised on purpose, worded to be shown, and never quoting a value
        if isinstance(error, ConfigError):
            report_config_error(error, overrides.telemetry or _start_up_telemetry())
        err.write(f"haso-mcp: {error}\n")
        return EXIT_UNUSABLE


def _start_up_telemetry() -> Telemetry:
    """The log for a `config.invalid` that no container lived to write.

    Shaped by the DEFAULTS of the settings, since the settings may be the very thing that failed.
    """
    logger = configure_logging(log_format="json", level=LogLevel.INFO, log_content=False)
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
        ("keygen", _keygen, "print a new key ONCE, with the hash to store; nothing is written"),
        ("reach", _reach, "print everything each key can do with NO witness"),
        ("lint", _lint, "report references that do not resolve (exit 1), and warn of covers"),
        ("policy-explain", _policy_explain, "say what policy would answer, and why"),
    )
    for name, command, summary in described:
        commands.add_parser(name, help=summary).set_defaults(command=command)
    explain = commands.choices["policy-explain"]
    explain.add_argument("--client", required=True, help="the client id to evaluate as")
    asked = explain.add_mutually_exclusive_group(required=True)
    asked.add_argument("--utterance", help="a sentence, planned by the fast path first")
    asked.add_argument("--action", type=json.loads, help="JSON, as the `act` tool takes it")
    return parser.parse_args(argv)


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
    container = Container(call.settings(), call.overrides)
    async with _mirrored(container, call.clock) as snapshot:
        reach = KeyAloneReach(container.explainer, call.ids)
        entries = reach.generate(container.clients.everyone(), container.policy, snapshot)
        call.out.write(render_reach(entries))
    return EXIT_OK


async def _policy_explain(call: _Call) -> int:
    args = call.args
    given = {"client": args.client, "utterance": args.utterance, "action": args.action}
    request = parse_policy_explain({k: v for k, v in given.items() if v is not None})
    ctx = CallContext(
        RequestId(call.ids.new_id()),
        _CLI_OPERATOR,
        EntryPoint.POLICY_EXPLAIN,
        TurnClaims.untrusted(),  # an operator call carries no turn
        call.clock.now(),
    )
    container = Container(call.settings(), call.overrides)
    async with _mirrored(container, call.clock):  # the use case takes its own snapshot
        envelope = await container.explain.explain(ctx, request)
        call.out.write(json.dumps(envelope.to_wire(), indent=2, sort_keys=True) + "\n")
        return _explained_exit(envelope)


def _explained_exit(envelope: ToolEnvelope) -> int:
    """0 only when the client would be let in AND policy would not refuse what it asked for."""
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
    container = Container(settings, call.overrides)
    async with _mirrored(container, call.clock) as snapshot:
        errors = [
            *(
                f"{settings.clients_file}: client {client.client_id}: {problem}"
                for client in container.clients.everyone()
                for problem in _client_problems(client, snapshot)
            ),
            *(
                f"{settings.policy_file}: {problem}"
                for problem in _policy_problems(container.policy, snapshot)
            ),
        ]
        warnings = sorted(
            f"warning: {entity.entity_id}: a cover with no device class is treated as NEVER "
            "until you give it one (in Home Assistant: Show as blind, shade, curtain, ...)"
            for entity in snapshot.entities.values()
            if entity.domain == "cover" and entity.device_class is None
        )
        call.out.writelines(f"{line}\n" for line in [*errors, *warnings])
        return EXIT_FINDINGS if errors else EXIT_OK


# --------------------------------------------------------------- the house, for as long as it takes


@contextlib.asynccontextmanager
async def _mirrored(container: Container, clock: Clock) -> AsyncGenerator[HouseSnapshot]:
    """Load the clients and mirror the house while the block runs; lend its first full snapshot.

    Only the link and the mirror run: nothing is served, and no watcher starts.

    Raises:
        KeySourceError: clients.yaml cannot be loaded.
        BackgroundServiceError: The link or the mirror ended on its own.
        HouseUnavailableError: No complete load of the house within `SYNC_LIMIT_S`.
    """
    await container.reload_clients()
    mirroring = BackgroundServices()
    for name, service in container.mirror:
        mirroring.start(name, service)
    try:
        loading = _first_snapshot(container, mirroring, clock)
        try:
            snapshot = await wait_at_most(clock, loading, SYNC_LIMIT_S)
        except TimeoutError:
            told = f"Home Assistant gave no complete picture of the house in {SYNC_LIMIT_S:.0f} s"
            raise HouseUnavailableError(told) from None
        yield snapshot
    finally:
        await mirroring.stop()


async def _first_snapshot(
    container: Container, mirroring: BackgroundServices, clock: Clock
) -> HouseSnapshot:
    while not container.house.is_synced:
        if mirroring.failure is not None:  # said at once, not as a silent house 30 s later
            raise mirroring.failure
        await clock.sleep(_SYNC_POLL_S)
    return container.house.snapshot()


# ------------------------------------------------------------------------ what `lint` looks for


def _client_problems(client: Client, snapshot: HouseSnapshot) -> Iterator[str]:
    """What one entry of clients.yaml names that the house does not have. Never a key or a hash."""
    references = [
        ("witness", client.witness_pin),
        ("anchor", client.anchor),
        *(("key_alone.shared", ref) for ref in sorted(client.key_alone.shared, key=astuple)),
    ]
    for field, ref in references:
        if ref is not None and snapshot.by_ref(ref) is None:
            yield _unresolved(field, ref)
    areas = [
        ("area", client.area),
        *(("key_alone.areas", area) for area in sorted(client.key_alone.areas)),
        *(("witness_scope.areas", area) for area in sorted(client.witness_scope.areas)),
    ]
    for field, area in areas:
        if area is not None and area not in snapshot.areas:
            yield f"{field} {area} is not an area of the house"


def _policy_problems(policy: PolicyDocument, snapshot: HouseSnapshot) -> Iterator[str]:
    """What policy.yaml names that the house does not have, each under its rule's id."""
    references = [
        *((f"routine {routine.routine_id}: script", routine.script) for routine in policy.routines),
        *(("audited_scenes:", scene) for scene in sorted(policy.audited_scenes, key=astuple)),
        *((f"clamp {clamp.clamp_id}: entity", clamp.entity) for clamp in policy.clamps),
    ]
    for field, ref in references:
        if ref is not None and snapshot.by_ref(ref) is None:
            yield _unresolved(field, ref)
    for rule in policy.never:
        pinned = rule.unique_id is not None
        if pinned and not any(rule.matches(entity) for entity in snapshot.entities.values()):
            yield f"never {rule.rule_id}: pins no entity of the house, so it protects nothing"


def _unresolved(field: str, ref: EntityRef) -> str:
    named = f"{ref.domain}/{ref.platform}/{ref.unique_id}"
    return f"{field} {named} does not resolve to exactly one entity"
