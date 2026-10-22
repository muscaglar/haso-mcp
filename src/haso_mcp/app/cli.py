"""The `haso-mcp` command: `serve`, `keygen`, three that evaluate, `insights` and `scenes`.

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
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import astuple, dataclass, replace
from datetime import timedelta
from pathlib import Path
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
    EntityRef,
    EntryPoint,
    EnvelopeStatus,
    HasoError,
    HouseEvent,
    HouseSnapshot,
    LinkDown,
    LinkDownReason,
    PolicyDocument,
    ReachEntry,
    RequestId,
    Scope,
    ToolEnvelope,
    TurnClaims,
)
from haso_house.household import resolve_calendars
from haso_house.insights import render_json, render_text, summarise
from haso_house.keys import generate_key
from haso_house.policy import KeyAloneReach, render_reach, request_caps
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
from haso_mcp.app.scene_commands import configure_scenes, scenes_command
from haso_mcp.arguments import parse_policy_explain
from haso_mcp.asgi import BackgroundServices
from haso_mcp.config import ConfigError, Settings, load_settings, report_config_error

EXIT_OK = 0
EXIT_FINDINGS = 1
"""`lint` found an error, or `policy-explain` named a request or a client that is turned away."""
EXIT_UNUSABLE = 2
"""Nothing could be evaluated or served: bad configuration, a crashed service, no house."""

SYNC_LIMIT_S = 30.0
"""Seconds an evaluating command waits for the first complete load of the house."""

_SYNC_POLL_S = 0.1

_REFUSED_BY_HOME_ASSISTANT = (
    "Home Assistant refused the token: in standalone mode, write a new long-lived access token "
    "of the server's own user into ha_token_file"
)
_CHECK_THE_ADDRESS = "check ha_url, the network and the certificate"
"""Both name the setting to look at and never its value."""

_SHARED_NOTES = (
    "warning: notes.directory of household.yaml can be written by its group or by others, and "
    "whoever writes there puts text in front of the language model: `chmod go-w` it unless "
    "that is meant"
)
"""What `lint` says where the server logs `household.notes.shared_directory`."""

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

    def settings(self) -> Settings:
        """The validated settings. Raises `ConfigError`."""
        return load_settings(self.args.config, self.environ)

    def evaluating(self, settings: Settings) -> Container:
        """The server's own wiring for a command that only evaluates, which leaves no record.

        The server runs beside it on the same `data_dir`, and its audit trail says what the
        HOUSE did: a `clients_loaded` there is how an owner proves that a revocation took effect.
        """
        return Container(settings, replace(self.overrides, audit=NoAuditLog()))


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
        ("keygen", _keygen, "print a new key ONCE, with the hash to store; nothing is written"),
        ("reach", _reach, "print everything each key can do with NO witness"),
        ("lint", _lint, "report references that do not resolve (exit 1); warn of wide reach"),
        ("policy-explain", _policy_explain, "say what policy would answer, and why"),
        ("insights", _insights, "sum up the audit log: asked, refused, missed, witnessed"),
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
        entities = _counted(len({entry.entity_id for entry in mine}), "entity", "entities")
        services = _counted(len({entry.service for entry in mine}), "service")
        line = f"{client.client_id}: with no witness it reaches {entities} through {services}"
        yield f"{line}, {request_caps(client, limits)}" if mine else line


def _counted(count: int, noun: str, plural: str | None = None) -> str:
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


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
        clients = container.clients.everyone()
        checks = [
            *_located(settings.clients_file, _client_checks(clients, snapshot)),
            *_located(settings.policy_file, _policy_checks(container.policy, snapshot)),
            *_located(settings.household_file, _household_checks(container, snapshot)),
        ]
        errors = [problem for problem in checks if problem]
        covers = sorted(
            f"warning: {entity.entity_id}: a cover with no device class is treated as NEVER "
            "until you give it one (in Home Assistant: Show as blind, shade, curtain, ...)"
            for entity in snapshot.entities.values()
            if entity.domain == "cover" and entity.device_class is None
        )
        wide = sorted(
            f"warning: client {client.client_id}: key_alone says `areas: all` with no `domains`, "
            "the widest reach a key alone can have; `haso-mcp reach` lists it"
            for client in clients
            if client.key_alone.all_areas and client.key_alone.domains is None
        )
        anchors = sorted(_anchor_warnings(clients, snapshot))
        household = container.household
        notes = [_SHARED_NOTES] if household is not None and household.notes_shared else []
        summary = (
            f"{_counted(len(errors), 'problem') if errors else 'no problems'} found: "
            f"{_counted(len(clients), 'client')}, {_counted(len(checks), 'reference')} checked, "
            f"{_counted(len(covers), 'cover')} without a device class"
        )
        call.out.writelines(
            f"{line}\n" for line in [*errors, *covers, *wide, *anchors, *notes, summary]
        )
        return EXIT_FINDINGS if errors else EXIT_OK


async def _insights(call: _Call) -> int:
    """Offline: it reads the audit files in `data_dir` and asks Home Assistant nothing."""
    until = call.clock.now()
    since = until - call.args.since
    path = call.settings().data_dir / AUDIT_FILE
    records = read_audit_since(path, since)
    if not records:  # a wrong `data_dir` must not read like a quiet week
        call.err.write(f"haso-mcp: no audit record since {since:%Y-%m-%d %H:%M} UTC in {path}\n")
    report = summarise(records, since=since, until=until)
    call.out.write(render_json(report) if call.args.json else render_text(report))
    return EXIT_OK


# --------------------------------------------------------------- the house, for as long as it takes


@contextlib.asynccontextmanager
async def _mirrored(container: Container, clock: Clock) -> AsyncGenerator[HouseSnapshot]:
    """Load the clients and mirror the house while the block runs; lend its first full snapshot.

    It owns the link and mirror tasks and stops them on exit; nothing is served.

    Raises:
        KeySourceError: clients.yaml cannot be loaded.
        BackgroundServiceError: The link or the mirror ended on its own.
        HouseUnavailableError: No complete load of the house within `SYNC_LIMIT_S`.
    """
    await container.clients.reload()  # the registry alone: a reload on record is the server's
    downs: list[LinkDownReason] = []  # heard from the link itself, which starts below

    def hear(event: HouseEvent) -> None:
        if isinstance(event, LinkDown):
            downs.append(event.reason)

    stop_hearing = container.link.listen(hear)
    mirroring = BackgroundServices()
    for name, service in container.mirror:
        mirroring.start(name, service)
    try:
        loading = _first_snapshot(container, mirroring, clock, downs)
        try:
            snapshot = await wait_at_most(clock, loading, SYNC_LIMIT_S)
        except TimeoutError:
            told = f"Home Assistant gave no complete picture of the house in {SYNC_LIMIT_S:.0f} s"
            if downs:  # the cause, on the line the person reads, and the setting to look at
                told += f": the link last went down with {downs[-1]} ({_CHECK_THE_ADDRESS})"
            raise HouseUnavailableError(told) from None
        yield snapshot
    finally:
        stop_hearing()
        await mirroring.stop()


async def _first_snapshot(
    container: Container,
    mirroring: BackgroundServices,
    clock: Clock,
    downs: Sequence[LinkDownReason],
) -> HouseSnapshot:
    while not container.house.is_synced:
        if mirroring.failure is not None:  # said at once, not as a silent house 30 s later
            raise mirroring.failure
        if LinkDownReason.AUTH_REJECTED in downs:  # the link retries in a minute: do not wait
            raise HouseUnavailableError(_REFUSED_BY_HOME_ASSISTANT)
        await clock.sleep(_SYNC_POLL_S)
    return container.house.snapshot()


# ------------------------------------------------------------------------ what `lint` looks for


def _located(where: object, checks: Iterable[str | None]) -> Iterator[str | None]:
    return (problem and f"{where}: {problem}" for problem in checks)


def _client_checks(clients: Sequence[Client], snapshot: HouseSnapshot) -> Iterator[str | None]:
    """One answer per thing clients.yaml names: None when the house has it, else what is wrong.

    Never a key or a hash.
    """
    for client in clients:
        entry = f"client {client.client_id}:"
        references = [
            ("witness", client.witness_pin),
            ("anchor", client.anchor),
            *(("key_alone.shared", ref) for ref in sorted(client.key_alone.shared, key=astuple)),
            *(("announce_from", source.entity) for source in client.announce_from),
        ]
        for field, ref in references:
            if ref is not None:
                yield _resolved(f"{entry} {field}", ref, snapshot)
        areas = [
            ("area", client.area),
            *(("key_alone.areas", area) for area in sorted(client.key_alone.areas)),
            *(("witness_scope.areas", area) for area in sorted(client.witness_scope.areas)),
        ]
        for field, area in areas:
            if area is not None:
                missing = f"{entry} {field} {area} is not an area of the house"
                yield None if area in snapshot.areas else missing


def _anchor_warnings(clients: Sequence[Client], snapshot: HouseSnapshot) -> Iterator[str]:
    """An anchor that resolves, and that the fast path ignores all the same.

    The planner's rule: it must stand in the client's own `area`, and belong to a device.
    """
    for client in clients:
        anchor = None if client.anchor is None else snapshot.by_ref(client.anchor)
        if anchor is None:  # none, or one that does not resolve, which `_client_checks` says
            continue
        if client.area is None:
            why = "the client has no `area`"
        elif anchor.area_id != client.area:
            why = f"it stands in {anchor.area_id or 'no area'}, not in {client.area}"
        elif anchor.device_id is None:
            why = "it has no device"
        else:
            continue
        yield (
            f"warning: client {client.client_id}: anchor {anchor.entity_id} is ignored: {why}; "
            "a sentence that names no area will miss on the fast path"
        )


def _policy_checks(policy: PolicyDocument, snapshot: HouseSnapshot) -> Iterator[str | None]:
    """The same for what policy.yaml names, each problem under its rule's id."""
    references = [
        *((f"routine {routine.routine_id}: script", routine.script) for routine in policy.routines),
        *(("audited_scenes:", scene) for scene in sorted(policy.audited_scenes, key=astuple)),
        *((f"clamp {clamp.clamp_id}: entity", clamp.entity) for clamp in policy.clamps),
        ("weather: entity", None if policy.weather is None else policy.weather.entity),
    ]
    for field, ref in references:
        if ref is not None:
            yield _resolved(field, ref, snapshot)
    for rule in policy.never:
        if rule.unique_id is not None:
            pins = any(rule.matches(entity) for entity in snapshot.entities.values())
            nothing = f"never {rule.rule_id}: pins no entity of the house, so it protects nothing"
            yield None if pins else nothing


def _household_checks(container: Container, snapshot: HouseSnapshot) -> Iterator[str | None]:
    """The same for what household.yaml names: a calendar or list the house lacks is not served."""
    config = None if container.household is None else container.household.config
    if config is not None and config.calendar is not None:
        listed = config.calendar.calendars
        _, missing = resolve_calendars(listed, container.house)
        for ref in listed:
            yield _unresolved("calendar", ref) if ref in missing else None
    if config is not None and config.todo is not None:
        for todo in config.todo.lists:
            yield _resolved(f"todo list {todo.name}:", todo.entity, snapshot)


def _resolved(field: str, ref: EntityRef, snapshot: HouseSnapshot) -> str | None:
    return None if snapshot.by_ref(ref) is not None else _unresolved(field, ref)


def _unresolved(field: str, ref: EntityRef) -> str:
    named = f"{ref.domain}/{ref.platform}/{ref.unique_id}"
    return f"{field} {named} does not resolve to exactly one entity"
