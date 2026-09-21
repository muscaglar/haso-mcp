"""The composition root: the only module that knows every concrete class.

`Container` builds the object graph once, from validated settings or from the doubles a test
injects through `Overrides`, and owns everything that runs in the background. Three things here
are the security design and not mere plumbing:

- ONE `ApprovalSeal`. Its only minter goes to the policy engine and the seal to the executor,
  so nothing but a policy decision can make the executor act. `claim_minter` is called here
  and nowhere else in production.
- ONE `NeverRules` and ONE `AuditedTargets`, shared by the policy engine and `VoiceHa`, so the
  two independent checks can never read different lists.
- ONE `KeyRegistry` behind the gate, both mount verifiers and every use case. It is reloaded
  every `clients_reload_s` and on SIGHUP, which is what makes revoking a key take seconds. A
  background service that ends on its own, this watcher above all, ends `run` with an error:
  the process restarts rather than serve without revocation.

The lifecycle lives in the ASGI lifespan, so whatever serves `Container.app` gets a working
house. Start-up: clients and outbox are loaded and put on record, then the background services
start in dependency order. Shutdown: the executor drains the runs it shielded from their
callers WHILE the link, the mirror and the audit sink still run, and only then are the services
cancelled, newest first. `run` serves the app (`haso_mcp.asgi.serve`) on the loopback address.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import secrets
import signal
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from starlette.types import ASGIApp

from haso_house import ha, usecases
from haso_house.audit import JsonlAuditLog
from haso_house.challenges import ChallengeBook
from haso_house.clock import SystemClock
from haso_house.domain import (
    CONTRACT_VERSION,
    ApprovalSeal,
    AuditedTargets,
    AuditEvent,
    AuditKind,
    AuditRecord,
    Mount,
    NeverRules,
    PolicyDocument,
)
from haso_house.executor import Executor
from haso_house.fast_path import FastPathPlanner, Recogniser
from haso_house.house_model import HouseModel
from haso_house.identifiers import RandomIdSource
from haso_house.keys import KeyRegistry, YamlKeySource
from haso_house.outbox import JsonlOutboxStore, Outbox
from haso_house.policy import PolicyDocumentError, PolicyDocumentParser, PolicyEngine
from haso_house.ports import (
    AuditSink,
    Clock,
    ConfigSource,
    HaLink,
    IdSource,
    KeySource,
    KeySourceError,
    LogEvent,
    MetricName,
    OutboxStore,
    OutboxStoreError,
    Telemetry,
    record_within,
    wait_at_most,
)
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.resolver import TargetResolver
from haso_house.taint import SessionTaint
from haso_house.telemetry import (
    ExportFailures,
    OtlpExtraMissingError,
    PrometheusMetrics,
    TelemetryFacade,
    build_tracer,
    configure_logging,
)
from haso_house.witness import EntityEdgeWitness, WitnessWatcher
from haso_mcp import __version__
from haso_mcp.asgi import BackgroundServices, build_asgi_app, refuse_public_listener, serve
from haso_mcp.auth import StaticKeyVerifier
from haso_mcp.auth_journal import AuthJournal
from haso_mcp.config import ConfigError, Settings, read_ha_token
from haso_mcp.gate import GateSettings, PreAuthGate
from haso_mcp.operator_server import OperatorServices, build_operator_server
from haso_mcp.routes import build_routes
from haso_mcp.voice_server import BusOutboxCue, VoiceServices, build_voice_server

_SERVICE_NAME = "haso-mcp"
_URI_SECRET_BYTES = 32

Serve = Callable[[ASGIApp], Awaitable[None]]
"""Serves an ASGI app, its lifespan included, until it is cancelled or told to exit."""

_Service = tuple[str, Callable[[], Coroutine[Any, Any, None]]]
"""A background service: a name for its task, and the `run` that ends only when cancelled."""


@dataclass(frozen=True, slots=True)
class Overrides:
    """Doubles for the outside world; None means the production implementation.

    With `ha_link`, `audit`, `outbox_store`, `key_source` and `policy` all given, the container
    touches no file and no network, which is how the tests run against the in-memory house.
    `serve` replaces `haso_mcp.asgi.serve`, so that `run` can be exercised without a socket.
    """

    ha_link: HaLink | None = None
    clock: Clock | None = None
    ids: IdSource | None = None
    telemetry: Telemetry | None = None
    audit: AuditSink | None = None
    outbox_store: OutboxStore | None = None
    key_source: KeySource | None = None
    policy: PolicyDocument | None = None
    serve: Serve | None = None


_NO_OVERRIDES = Overrides()


class Container:
    """The wired server: `app` is its ASGI application, `run` serves it until cancelled."""

    def __init__(self, settings: Settings, overrides: Overrides = _NO_OVERRIDES) -> None:
        """Build the whole object graph. Nothing runs and nothing is loaded until `app` starts.

        Raises:
            NonLoopbackBindError: `bind_host` is not a literal loopback address.
            ConfigError: policy.yaml, the Home Assistant credential, `data_dir`, an owner-written
                text or the tracing set-up cannot be used.
        """
        refuse_public_listener(settings.bind_host)
        self._settings = settings
        # Logging FIRST: the SDK configures the root logger itself when a server object is
        # built before anybody else did, and its handler would print unredacted records.
        telemetry, metrics_page = _telemetry_of(settings, overrides)
        self._telemetry = telemetry
        self._clock = clock = overrides.clock or SystemClock()
        self._ids = ids = overrides.ids or RandomIdSource()
        self._policy = overrides.policy or _load_policy(settings.policy_file, telemetry)
        self._audit = audit = overrides.audit or _audit_log(settings, clock, telemetry)
        self._jsonl_outbox: JsonlOutboxStore | None = None
        store = overrides.outbox_store
        if store is None:
            store = self._jsonl_outbox = JsonlOutboxStore(_data_file(settings, "outbox.jsonl"))
        self._outbox = Outbox(
            store, clock, ids, telemetry, uri_secret=secrets.token_bytes(_URI_SECRET_BYTES)
        )
        key_source = overrides.key_source or YamlKeySource(settings.clients_file)
        self._registry = KeyRegistry(key_source, clock, telemetry)
        self._cue = BusOutboxCue()
        self._journal = AuthJournal(audit, clock, telemetry)
        self._serve = overrides.serve or functools.partial(
            serve, host=settings.bind_host, port=settings.bind_port, on_exit=self._cue.close
        )
        self._hangup = asyncio.Event()
        self._background = BackgroundServices()
        self._start_failure: Exception | None = None

        link, services = overrides.ha_link, list[_Service]()
        if link is None:
            link = real_link = _home_assistant_link(settings, clock, ids, telemetry)
            services.append(("link", real_link.run))
        self._app = self._wire(link, services, metrics_page)

    def _wire(
        self, link: HaLink, services: list[_Service], metrics_page: Callable[[], bytes]
    ) -> ASGIApp:
        """Wire the core, the use cases and the two mounts, as the module docstring asks."""
        clock, ids, telemetry = self._clock, self._ids, self._telemetry
        audit, registry, outbox = self._audit, self._registry, self._outbox
        settings, policy = self._settings, self._policy

        # The core around the one link. Engine and facade share the lists; the engine alone mints.
        never = NeverRules.with_additions(policy.never)
        audited = AuditedTargets.of(policy)
        seal = ApprovalSeal()
        model = HouseModel(link, clock, telemetry)
        resolver = TargetResolver(clock, telemetry)
        engine = PolicyEngine(policy, never, audited, seal.claim_minter(), clock, telemetry)
        voice_ha = ha.VoiceHa(link, model, never, audited, telemetry, clock=clock)
        self._executor = executor = Executor(voice_ha, seal, audit, clock, telemetry)
        book = ChallengeBook(clock, ids, telemetry, ttl_s=policy.challenge_ttl_s)
        feed = ha.WitnessHa(link)  # the watcher gets the book as an inbox: it only offers evidence
        watcher = WitnessWatcher(
            feed, [EntityEdgeWitness(feed, telemetry)], book, registry, model, telemetry
        )
        # In dependency order; shutdown cancels them newest first.
        self._to_run: list[_Service] = [
            *services,
            ("house-model", model.run),
            ("witness-watcher", watcher.run),
            ("clients-watcher", self._watch_clients),
        ]

        # The use cases, each handed the narrowest role it needs.
        limiter = TokenBucketLimiter(clock, telemetry)
        taint = SessionTaint(clock, telemetry)
        guard = usecases.Admission(limiter, audit, clock, telemetry)
        planner = FastPathPlanner(Recogniser(voice_ha), telemetry)
        deps = usecases.ActuationDeps(
            guard, taint, registry, model, engine, executor, book, limiter, audit, clock, ids,
            telemetry,
        )  # fmt: skip
        announcements = usecases.AnnouncementService(
            guard, registry, outbox, self._cue, taint, audit, clock, telemetry
        )
        reads = usecases.ReadService(
            guard, model, resolver, engine, voice_ha, clock, telemetry,
            persona=_owner_text("persona_file", settings.persona_file),
            quirks=_owner_text("quirks_file", settings.quirks_file),
        )  # fmt: skip
        hello = usecases.HelloService(guard, engine, outbox, clock, telemetry)
        voice = VoiceServices(
            control=usecases.ControlService(deps, resolver, routines=policy.routines),
            fast_path=usecases.FastPathService(deps, planner),
            reads=reads,
            node=usecases.NodeService(hello, announcements),
            guard=guard,
            clients=registry,
        )
        explain = usecases.ExplainService(
            guard, model, registry, resolver, planner, engine, ids, telemetry, clock
        )
        operator = OperatorServices(
            usecases.OperatorService(
                guard, model, registry, ha.OperatorHa(link), audit, clock, telemetry
            ),
            explain,
            guard,
            registry,
        )

        # The adapter. The gate asks the SAME registry as the verifiers behind it.
        gate_settings = GateSettings(settings.allowed_hosts, settings.max_body_bytes)
        routes = build_routes(
            announce=announcements, clients=registry, guard=guard, metrics_page=metrics_page,
            clock=clock, ids=ids, telemetry=telemetry,
        )  # fmt: skip
        return build_asgi_app(
            voice=build_voice_server(voice, clock, ids, telemetry, cue=self._cue),
            operator=build_operator_server(operator, clock, ids, telemetry),
            verifiers={
                mount: StaticKeyVerifier(registry, mount) for mount in (Mount.VOICE, Mount.OPERATOR)
            },
            routes=routes,
            gate=lambda app: PreAuthGate(
                app, gate_settings, registry.authenticate, self._journal, clock, telemetry
            ),
            allowed_hosts=settings.allowed_hosts,
            lifespan=self._lifespan,
        )

    @property
    def app(self) -> ASGIApp:
        """The ASGI application, gate included. Its lifespan starts and stops the house."""
        return self._app

    async def run(self) -> None:
        """Serve `app` until cancelled or signalled to exit; SIGHUP reloads the clients at once.

        Raises:
            ConfigError: The start-up failed (clients.yaml or the outbox could not be loaded).
            BackgroundServiceError: A service ended on its own. The app was shut down first.
            ServerStartError: The HTTP server could not start (the address is taken).
        """
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGHUP, self._hangup.set)
        serving = asyncio.ensure_future(self._serve(self._app))
        crashed = asyncio.ensure_future(self._background.crashed.wait())
        try:
            await asyncio.wait({serving, crashed}, return_when=asyncio.FIRST_COMPLETED)
        finally:  # a crash or a cancellation: the server is told to stop, its shutdown awaited
            loop.remove_signal_handler(signal.SIGHUP)
            serving.cancel()
            crashed.cancel()
            await asyncio.gather(serving, crashed, return_exceptions=True)
        # The app's own account first: of a failed start-up the server knows only THAT it failed.
        if failure := self._start_failure or self._background.failure:
            raise failure
        serving.result()  # the server ended by itself: with its own error, if it had one

    async def reload_clients(self) -> None:
        """Load the clients document now, changed or not, and put the new serial on record.

        Raises:
            KeySourceError: It could not be loaded. The previous document stays in force.
        """
        await self._registry.reload()
        await self._clients_loaded()

    # -------------------------------------------------------------------------------- lifecycle

    @contextlib.asynccontextmanager
    async def _lifespan(self) -> AsyncGenerator[None]:
        try:
            await self._load()
        except Exception as error:
            self._start_failure = error
            raise
        for name, run in self._to_run:
            self._background.start(name, run)
        self._telemetry.event(
            LogEvent.SERVER_STARTED,
            mode=self._settings.mode,
            version=__version__,
            contract=CONTRACT_VERSION,
            mounts=[mount.value for mount in Mount],
        )
        try:
            yield
        finally:
            await self._shut_down()

    async def _load(self) -> None:
        """All of a start-up that can fail. It starts nothing, so a failure leaves nothing."""
        try:
            await self.reload_clients()
            await self._outbox.load()
        except (KeySourceError, OutboxStoreError) as error:  # both messages are fixed text
            ours = isinstance(error, OutboxStoreError)
            source = ConfigSource.SETTINGS_FILE if ours else ConfigSource.CLIENTS_FILE
            told = f"data_dir: {error}" if ours else str(error)
            raise _config_error(source, told, error) from None
        store = self._jsonl_outbox
        if store is not None and (store.unreadable_lines or store.compaction_failed):
            self._telemetry.event(
                LogEvent.OUTBOX_STORE_REPAIRED,
                lines=store.unreadable_lines,
                tidied=not store.compaction_failed,
            )
        await self._put_on_record(AuditEvent.POLICY_LOADED, self._policy.serial)
        self._telemetry.event(
            LogEvent.CONFIG_LOADED,
            mode=self._settings.mode,
            policy_serial=self._policy.serial,
            clients_serial=self._registry.serial,
        )
        self._telemetry.gauge(MetricName.CONTRACT_VERSION, CONTRACT_VERSION)

    async def _shut_down(self) -> None:
        self._telemetry.event(LogEvent.SERVER_STOPPING)
        self._cue.close()
        try:
            # Drained BEFORE anything stops: a shielded run still needs the link to reach the
            # house and the audit sink to leave its record. Its own time limits bound the wait.
            await self._executor.aclose()
        finally:  # also when an impatient second cancellation cut the drain short
            await self._background.stop()
            await self._journal.flush()

    async def _watch_clients(self) -> None:
        """The revocation trigger: poll the clients document, or reload it at once on SIGHUP."""
        interval_s = self._settings.clients_reload_s
        while True:
            try:
                await wait_at_most(self._clock, self._hangup.wait(), interval_s)
            except TimeoutError:
                if await self._registry.reload_if_changed():
                    await self._clients_loaded()
            else:
                self._hangup.clear()
                with contextlib.suppress(KeySourceError):  # the registry logged it; keep watching
                    await self.reload_clients()

    async def _clients_loaded(self) -> None:
        # A node that is still welcome listens again and is checked again; a revoked one is not.
        self._cue.end_streams()
        await self._put_on_record(AuditEvent.CLIENTS_LOADED, self._registry.serial)

    async def _put_on_record(self, event: AuditEvent, serial: int) -> None:
        # Written after the fact, so the load stands whatever becomes of the record. The bounded
        # write reports a record it lost and never raises: no sink can end the clients watcher.
        record = AuditRecord(
            at=self._clock.now(), kind=AuditKind.CONFIG, event=event, serial=serial
        )
        await record_within(self._audit, record, self._clock, self._telemetry)


def _config_error(source: ConfigSource, told: str, error: Exception) -> ConfigError:
    """A start-up failure as one line and the error's class. Never chain it: `error` may quote."""
    return ConfigError(source, told, error_type=type(error).__name__)


def _telemetry_of(
    settings: Settings, overrides: Overrides
) -> tuple[Telemetry, Callable[[], bytes]]:
    """The telemetry, logging configured first, and what renders the `/metrics` page."""
    if overrides.telemetry is not None:
        return overrides.telemetry, bytes  # a double keeps no Prometheus registry: an empty page
    logger = configure_logging(
        log_format=settings.log_format,
        level=settings.log_level,
        log_content=settings.log_content,
    )
    metrics = PrometheusMetrics()
    try:
        tracer = build_tracer(
            service_name=_SERVICE_NAME,
            otlp_endpoint=settings.otlp_endpoint,
            on_export_failure=ExportFailures(logger, metrics).span_export_failed,
        )
    except OtlpExtraMissingError as error:  # its message names the extra to install
        raise _config_error(ConfigSource.SETTINGS_FILE, str(error), error) from None
    return TelemetryFacade(logger, tracer, metrics), metrics.render


def _data_file(settings: Settings, name: str) -> Path:
    """A file of the server's own in `data_dir`, which has to be there and writable NOW.

    With an audit trail that can never be written every actuation fails closed, for ever, in a
    process that looks healthy: a missing directory, or the other Unix user's, stops the start.
    """
    if not os.access(settings.data_dir, os.W_OK | os.X_OK):
        told = f"data_dir {settings.data_dir} is missing or cannot be written"
        missing = not settings.data_dir.is_dir()
        raise _config_error(
            ConfigSource.SETTINGS_FILE, told, FileNotFoundError() if missing else PermissionError()
        )
    return settings.data_dir / name


def _audit_log(settings: Settings, clock: Clock, telemetry: Telemetry) -> JsonlAuditLog:
    return JsonlAuditLog(
        _data_file(settings, "audit.jsonl"),
        telemetry,
        clock=clock,
        max_bytes=settings.audit_max_mb * 1024 * 1024,
        keep_files=settings.audit_keep_files,
    )


class _NoRepeatsLoader(yaml.SafeLoader):
    """The safe YAML loader, but a key written twice is an error, as it is in clients.yaml.

    PyYAML lets the last one win, silently: a second `never:` would drop the owner's first pins.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.MarkedYAMLError(problem="a repeated key", problem_mark=node.start_mark)
        return mapping


def _load_policy(path: Path, telemetry: Telemetry) -> PolicyDocument:
    """Read and parse policy.yaml. A failure names the file and the place, never a value."""
    try:
        raw = yaml.load(path.read_bytes(), Loader=_NoRepeatsLoader)  # noqa: S506  a SafeLoader
        return PolicyDocumentParser(telemetry).parse(raw)
    except PolicyDocumentError as error:
        failure = _config_error(ConfigSource.POLICY_FILE, f"policy file {path}: {error}", error)
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as error:
        mark = getattr(error, "problem_mark", None)  # a line number is said, the line never
        where = f" (near line {mark.line + 1})" if mark else ""
        told = f"policy file {path}: cannot be read as YAML, or a key is written twice{where}"
        failure = _config_error(ConfigSource.POLICY_FILE, told, error)
    raise failure  # out here, so that a YAML error, which quotes the file, is not chained to it


def _owner_text(key: str, path: Path | None) -> str:
    """The text of an owner-written resource; empty when the owner configured none."""
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:  # missing, another user's, or not UTF-8
        failure = _config_error(ConfigSource.SETTINGS_FILE, f"{key} {path} cannot be read", error)
    raise failure


def _home_assistant_link(
    settings: Settings, clock: Clock, ids: IdSource, telemetry: Telemetry
) -> ha.WsHaLink:
    """The one connection to Home Assistant. The credential goes to the link and nowhere else."""
    link_settings = ha.LinkSettings(
        mode=settings.mode,
        url=settings.ha_url or "",
        token=read_ha_token(settings, os.environ),
    )
    return ha.WsHaLink(link_settings, ha.WebsocketsTransport(), clock, ids, telemetry)
