"""The composition root: the only module that knows every concrete class.

It builds the server in three steps, each in a module of its own:

1. `startup`: load what can fail (the policy, the audit log, the data directory, the link).
2. `core`: build the security core, the objects every decision goes through.
3. Here: hand each use case the narrowest role it needs, then build the three mounts.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import secrets
import signal
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from starlette.types import ASGIApp

from haso_house import ha, usecases
from haso_house.audit import AUDIT_FILE
from haso_house.clock import RandomIdSource, SystemClock
from haso_house.domain import (
    CONTRACT_VERSION,
    AuditEvent,
    AuditKind,
    AuditRecord,
    Mount,
    PolicyDocument,
)
from haso_house.fast_path import FastPathPlanner
from haso_house.household import Mailbox
from haso_house.keys import KEY_MEMORY_FILE, KeyMemory, KeyRegistry, YamlKeySource
from haso_house.outbox import JsonlOutboxStore, Outbox
from haso_house.ports import (
    AgentSceneStore,
    AuditSink,
    Clock,
    ConfigSource,
    ExplainUseCase,
    HaLink,
    IdSource,
    KeySource,
    KeySourceError,
    LogEvent,
    MetricName,
    OutboxStore,
    OutboxStoreError,
    PolicyExplainer,
    Telemetry,
    record_within,
    wait_at_most,
)
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.taint import SessionTaint
from haso_mcp import __version__
from haso_mcp.app.core import SecurityCore
from haso_mcp.app.household import Household, HouseholdDeps, wire_household
from haso_mcp.app.location import wire_location
from haso_mcp.app.reads import wire_reads, wire_spoken
from haso_mcp.app.scenes import wire_scenes
from haso_mcp.app.startup import (
    build_telemetry,
    config_error,
    data_file,
    home_assistant_link,
    load_policy,
    open_audit_log,
)
from haso_mcp.app.vocabulary import wire_vocabulary
from haso_mcp.app.weather import wire_weather
from haso_mcp.app.words import OldWords
from haso_mcp.asgi import BackgroundServices, build_asgi_app, refuse_public_listener, serve
from haso_mcp.auth import StaticKeyVerifier
from haso_mcp.auth_journal import AuthJournal
from haso_mcp.config import Settings
from haso_mcp.gate import GateSettings, PreAuthGate
from haso_mcp.operator_server import OperatorServices, build_operator_server
from haso_mcp.routes import build_routes
from haso_mcp.voice_server import BusOutboxCue, VoiceServices, build_voice_server

_URI_SECRET_BYTES = 32

Serve = Callable[[ASGIApp], Awaitable[None]]
"""Serves an ASGI app, its lifespan included, until it is cancelled or told to exit."""

_Service = tuple[str, Callable[[], Coroutine[Any, Any, None]]]
"""A background service: a name for its task, and the `run` that ends only when cancelled."""


@dataclass(frozen=True, slots=True)
class Overrides:
    """Doubles for the outside world; None means the production implementation.

    With `ha_link`, `audit`, `outbox_store`, `key_source`, `policy` and `scene_store` all given,
    the container touches no file and no network; `serve` lets `run` be exercised without one.
    """

    ha_link: HaLink | None = None
    transport: ha.WsTransport | None = None
    """What the REAL link connects over: for a test of what that link finds out by itself."""
    clock: Clock | None = None
    ids: IdSource | None = None
    telemetry: Telemetry | None = None
    audit: AuditSink | None = None
    outbox_store: OutboxStore | None = None
    key_source: KeySource | None = None
    key_memory: KeyMemory | None = None
    """What keeps a key out that was taken out: with a `key_source`, for this process alone."""
    policy: PolicyDocument | None = None
    serve: Serve | None = None
    mailbox: Mailbox | None = None
    scene_store: AgentSceneStore | None = None


_NO_OVERRIDES = Overrides()


class Container:
    """The wired server: `app` is its ASGI application, `run` serves it until cancelled."""

    def __init__(self, settings: Settings, overrides: Overrides = _NO_OVERRIDES) -> None:
        """Build the whole object graph. Nothing runs and nothing is loaded until `app` starts.

        Raises:
            NonLoopbackBindError: `bind_host` is not a literal loopback address.
            ConfigError: policy.yaml, the credential, `data_dir`, an owner text or tracing fails.
        """
        refuse_public_listener(settings.bind_host)
        self._settings = settings
        # Logging first: the SDK configures the root logger itself when a server object is
        # built before anybody else did, and its handler would print unredacted records.
        if overrides.telemetry is not None:  # a double keeps no Prometheus registry: empty page
            telemetry, metrics_page = overrides.telemetry, bytes
        else:
            telemetry, metrics_page = build_telemetry(settings)
        self._telemetry = telemetry
        self._clock = clock = overrides.clock or SystemClock()
        self._ids = ids = overrides.ids or RandomIdSource()
        self._policy = overrides.policy or load_policy(settings.policy_file, telemetry)
        self._audit = audit = overrides.audit or open_audit_log(settings, clock, telemetry)
        self._jsonl_outbox: JsonlOutboxStore | None = None
        store = overrides.outbox_store
        if store is None:
            store = self._jsonl_outbox = JsonlOutboxStore(data_file(settings, "outbox.jsonl"))
        self._outbox = Outbox(
            store, clock, ids, telemetry, uri_secret=secrets.token_bytes(_URI_SECRET_BYTES)
        )
        key_source = overrides.key_source or YamlKeySource(settings.clients_file)
        ceiling = self._policy.limits.key_alone_max_entities  # a client's own cap only lowers it
        memory = overrides.key_memory
        if memory is None and overrides.key_source is None:
            memory = KeyMemory(clock, data_file(settings, KEY_MEMORY_FILE))
        self._registry = KeyRegistry(
            key_source, clock, telemetry, key_alone_ceiling=ceiling, memory=memory
        )
        self._cue = BusOutboxCue()
        self._journal = AuthJournal(audit, clock, telemetry)
        self._serve = overrides.serve or functools.partial(
            serve, host=settings.bind_host, port=settings.bind_port, on_exit=self._cue.close
        )
        self._hangup = asyncio.Event()
        self._background = BackgroundServices(
            lambda task, error_type, where: telemetry.event(
                LogEvent.SERVER_SERVICE_CRASHED, task=task, error_type=error_type, where=where
            )
        )
        self._start_failure: Exception | None = None
        self._mailbox, self._scene_store = overrides.mailbox, overrides.scene_store

        link, services = overrides.ha_link, list[_Service]()
        if link is None:
            link = real_link = home_assistant_link(
                settings, overrides.transport or ha.WebsocketsTransport(), clock, ids, telemetry
            )
            services.append(("link", real_link.run))
        self._app = self._wire(link, services, metrics_page)
        if settings.audit_text_days is not None and overrides.audit is None:
            path, days = settings.data_dir / AUDIT_FILE, settings.audit_text_days
            self._to_run.append(("audit-words", OldWords(path, days, clock, telemetry).run))

    def _wire(
        self, link: HaLink, services: list[_Service], metrics_page: Callable[[], bytes]
    ) -> ASGIApp:
        """Wire the core, the use cases and the mounts."""
        clock, ids, telemetry = self._clock, self._ids, self._telemetry
        audit, registry, outbox = self._audit, self._registry, self._outbox
        settings, policy, routines = self._settings, self._policy, self._policy.routines

        core = SecurityCore.build(link, policy, registry, audit, clock, ids, telemetry)
        model, resolver, engine, voice_ha = core.model, core.resolver, core.engine, core.voice_ha
        self._executor = core.executor
        # What `cli` borrows to evaluate. They read and describe; the executor stays private.
        self.policy, self.clients, self.house, self.link = policy, registry, model, link
        self.explainer: PolicyExplainer = engine
        self.mirror: tuple[_Service, ...] = (*services, ("house-model", model.run))
        # The use cases, each handed the narrowest role it needs.
        limiter = TokenBucketLimiter(clock, telemetry)
        taint = SessionTaint(clock, telemetry)
        self._guard = guard = usecases.Admission(limiter, audit, clock, telemetry)
        planner = FastPathPlanner(voice_ha, telemetry, routines=routines)
        muted = usecases.MutedVolumes(telemetry)  # what `unmute` sets back; `policy_explain` too
        deps = usecases.ActuationDeps(
            guard, taint, registry, model, engine, core.executor, core.book, limiter, audit,
            clock, ids, telemetry, usecases.UndoMemory(clock, telemetry),
            usecases.AnswerMemory(clock, telemetry), policy.limits, muted,
        )  # fmt: skip
        announcements = usecases.AnnouncementService(
            guard, engine, outbox, taint, audit, clock, telemetry
        )
        pull = usecases.AnnouncementPull(
            core.feed, model, registry, limiter, outbox, self._cue, audit, clock, telemetry
        )
        spoken = wire_spoken(policy)  # the words beside a read's values, and their time zone
        scenes = wire_scenes(policy, self._scene_store, settings.data_dir, deps, self._cue)
        vocabulary = wire_vocabulary(policy, audit, clock, scenes)
        # In dependency order; shutdown cancels them newest first.
        self._to_run: list[_Service] = [
            *self.mirror,
            ("witness-watcher", core.watcher.run),
            ("announcement-pull", pull.run),
            ("vocabulary-counts", vocabulary.run),
            *([] if scenes is None else [("agent-scenes", scenes.book.run)]),
            ("clients-watcher", self._watch_clients),
        ]
        reads = wire_reads(
            guard, model, resolver, engine, voice_ha, clock, telemetry, settings, vocabulary, spoken
        )
        voice = VoiceServices(
            control=usecases.ControlService(deps, resolver, routines=routines, spoken=spoken),
            fast_path=usecases.FastPathService(
                deps, planner, routines=routines, scenes=scenes, spoken=spoken
            ),
            reads=reads,
            node=announcements,
            guard=guard,
            clients=registry,
            weather=wire_weather(policy, link, model, guard, clock, spoken),
            location=wire_location(policy, link, guard, clock),
            scenes=scenes,
        )
        self.explain: ExplainUseCase = usecases.ExplainService(
            guard, model, registry, resolver, planner, engine, ids, telemetry, clock,
            routines=routines, scenes=scenes, muted=muted,
        )  # fmt: skip
        operator = OperatorServices(
            usecases.OperatorService(
                guard, model, registry, ha.OperatorHa(link), audit, clock, telemetry
            ),
            self.explain,
            guard,
            registry,
        )

        # The household mount, ONLY when the owner configured one. This is its one place.
        self.household: Household | None = None
        if settings.household_file is not None:
            shared = HouseholdDeps(
                link,
                model,
                guard,
                core.book,
                limiter,
                audit,
                deps.answers,
                deps.undo,
                taint,
                registry,
                clock,
                ids,
                telemetry,
                spoken,
            )
            self.household = wire_household(settings.household_file, shared, self._mailbox)
            self._to_run.extend(self.household.services)
        self._mounts = [m for m in Mount if m is not Mount.HOUSEHOLD or self.household]

        # The adapter. The gate asks the same registry as the verifiers behind it.
        gate_settings = GateSettings(settings.allowed_hosts, settings.max_body_bytes)
        return build_asgi_app(
            voice=build_voice_server(
                voice, clock, ids, telemetry, cue=self._cue, routines=policy.routines
            ),
            operator=build_operator_server(operator, clock, ids, telemetry),
            household=self.household.server if self.household else None,
            verifiers={mount: StaticKeyVerifier(registry, mount) for mount in self._mounts},
            routes=build_routes(metrics_page=metrics_page),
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
        # The app's own account first: of a failed start-up the server knows only that it failed.
        if failure := self._start_failure or self._background.failure:
            raise failure
        serving.result()  # the server ended by itself: with its own error, if it had one

    async def reload_clients(self) -> None:
        """Load the clients document now, changed or not, and put the new serial on record.

        Raises `KeySourceError` when it cannot be loaded; the previous document stays in force.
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
            mounts=[mount.value for mount in self._mounts],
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
            raise config_error(source, told, error) from None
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
        if self._settings.ha_token_travels_in_clear:
            self._telemetry.event(LogEvent.HA_LINK_CLEARTEXT)
        if self.household is not None and self.household.notes_shared:
            self._telemetry.event(LogEvent.HOUSEHOLD_NOTES_SHARED_DIRECTORY)
        self._telemetry.gauge(MetricName.CONTRACT_VERSION, CONTRACT_VERSION)

    async def _shut_down(self) -> None:
        self._telemetry.event(LogEvent.SERVER_STOPPING)
        self._cue.close()
        try:
            # Drained before anything stops: a shielded run still needs the link to reach the
            # house and the audit sink to leave its record. Its own time limits bound the wait.
            await self._executor.aclose()
        finally:  # also when an impatient second cancellation cut the drain short
            await self._background.stop()
            # The refusals and auth failures still tallied: a restart must not lose their count.
            await self._guard.flush()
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
        # One that is still welcome listens again and is checked again; a revoked one is not.
        self._cue.end_streams(self._registry.changed)
        await self._put_on_record(AuditEvent.CLIENTS_LOADED, self._registry.serial)

    async def _put_on_record(self, event: AuditEvent, serial: int) -> None:
        # Written after the fact, so the load stands whatever becomes of the record. The bounded
        # write reports a record it lost and never raises: no sink can end the clients watcher.
        record = AuditRecord(
            at=self._clock.now(), kind=AuditKind.CONFIG, event=event, serial=serial
        )
        await record_within(self._audit, record, self._clock, self._telemetry)
