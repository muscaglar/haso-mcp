# Architecture

This document explains how haso-mcp is put together and why. `docs/CONTRACTS.md` fixes what clients see,
`docs/TELEMETRY.md` fixes what operators see, `docs/ENGINEERING.md` is the coding standard. Examples use a
fictional house, Elm Cottage (hallway, kitchen, lounge, study, bedroom).

## 1. Purpose

What the server is and is not: `README.md`. The design follows from one assumption: a client can be wrong
(a prompt-injected model) or hostile (a stolen key), and the server bounds the harm either can do.

## 2. Two packages, and why

```
src/haso_house/   the core: everything that knows about a house. Imports neither mcp nor starlette.
src/haso_mcp/     the adapter: MCP + HTTP on the outside, application services on the inside,
                  plus the composition root.
```

The MCP Python SDK moves fast (2.x removed sessions, renamed its server class and changed confirmation
rounds). Everything that matters for safety lives in `haso_house` and is tested without any protocol, so
an SDK break costs a weekend in `haso_mcp`, not a rewrite. The same split keeps the security review small:
`haso_mcp` translates and authenticates, and has no way to reach Home Assistant except through the
application services.

## 3. Package map

One line per module; `[tests/x]` is where its tests are. Modules without one are the shared contracts, tested
in `tests/domain/`, `tests/ports/`, `tests/clock/` and `tests/testing/`. Every package directory has a small
public surface, its `__init__.py`: everyone else imports a package's names from the package itself, never
from a module inside it (an import-linter contract enforces it), so its inside can be reorganised without
touching an importer. A meta-test holds `tests/` to the same rule for the shared packages `domain`, `ports`
and `testing`.

```
src/haso_house/
  domain/                 frozen dataclasses, enums, NewTypes; no I/O, no clock
    __init__.py           THE PUBLIC SURFACE: everyone else writes `from haso_house.domain import X`
    errors.py             HasoError and the errors the domain itself raises
    ids.py                identifier NewTypes, parse_entity_id; JsonValue, JsonObject, frozen_object
    entities.py           EntityRef (domain + platform + unique_id), Entity, Area, EntityState; HouseSnapshot
                          (`areas_called`: the ONE rule for which areas a name means); folded; singular_key,
                          singular_sentence and may_mean_more, the English plural rule names are ALSO matched
                          by, exact first
    clients.py            Scope; Client, scopes of reach and `covers` (the ONE rule for what a scope reaches: areas
                          or all, domains, pins, labels), witness pin rules; key_hash, the clients document, KeyCheck
    calls.py              EntryPoint/EntryPointSpec catalogue, MOUNT_CLIENT_KINDS, door_refusal (the ONE door rule);
                          TurnClaims (_meta); CallContext
    envelope.py           reason codes, server-authored wording, ToolEnvelope and the contract version
    actions.py            Tier, the entity caps' defaults (6, 12) and bounds (32, 64); ActionKind, ClampKind (the
                          numbers a clamp bounds), NumericClamp and `clamp_for` (which clamp bounds a number),
                          TargetSelector (ALL_AREAS), ActRequest, RoutineRequest, UtteranceRequest; Recognition,
                          FastPathPlan, FastPathMiss
    agent_scenes.py       AgentScene and SceneLight, what a scene keeps; `seen_light`, how a light is kept, inside
                          the clamps; the scenes file's wire form; `saved_beside` and `without`, the rules a store
                          keeps; the two scene requests and the sentences of the two tools
    lights.py             LightLook, what `set_light` asks a light to look like; the CSS colour names, the
                          warmth words; `parts_taken`: what a light takes, by its `supported_color_modes`
    household.py          the household mount's vocabulary: AgendaRange, CalendarEvent (four fields and no
                          more), NotesSearchRequest, Note, NoteSource, TodoItem, TodoItemRequest, their
                          limits; `printable_line` and `open_todo_items`, which reduce somebody else's text
    services.py           HouseService: THE frozen table of (domain, service); ACTUATABLE_DOMAINS, SCOPE_DOMAINS;
                          SERVICE_DATA (a colour is three whole numbers, frozen once checked); ServiceCall;
                          CallStatus, EntityOutcome, ExecutionReport
    policy.py             NeverRule, the built-in NEVER list, NEVER_SERVICE_DOMAINS; PolicyDocument, clamps,
                          routines, RoutineNames (the ONE rule for which routine a sentence names), the colour
                          opt-in, KEY_ALONE_SERVICES, AuditedTargets
    challenges.py         server-observed evidence and proofs; Challenge, ConfirmedChallenge; confirmation rounds
    decisions.py          ApprovedAction, ActuationRef, ApprovalSeal, ApprovalMinter: only a policy engine can mint;
                          ProposedAction (EntityAction | RoutineRun | SceneRun: an `act` per light of a scene),
                          Decision, explanations, ReachEntry
    queries.py            find/resolve, the query tool's readings, the operator's diagnostic types
    ha_messages.py        the typed requests and events of the one HA connection
    weather.py            the weather read: WeatherWhen, the fixed condition vocabulary, and the ONLY shape a
                          provider's data can take (`typed_forecast`: typed fields, no text)  [tests/domain]
    location.py           where the house is: LocationConfig (the owner's decimals and words), HouseLocation
                          (the ONLY shape Home Assistant's configuration takes here; rounded in `to_wire`)
                          [tests/domain]
    spoken.py             spoken forms: SpokenLanguage, SpokenConfig (policy.yaml's `spoken`), and Wording,
                          what a language must say: a reading, a duration, a time of day, a day [tests/domain]
    spoken_en_gb.py       British English: THE one place the words are chosen ("two minutes to seven in the
                          morning", "twenty-one and a half degrees"); another language is a module beside it
    spoken_forms.py       SpokenForms: WHEN words are given (off, no zone, an unknown unit: none), a state's
                          text read as a number, moment, day or time; WORDINGS; `with_spoken` [tests/domain]
    outbox.py             announcements, node_hello, resource URIs
    audit.py              audit records and AuditEvent
  ports/                  small typing.Protocols, errors next to the port that raises them
    __init__.py           THE PUBLIC SURFACE: everyone else writes `from haso_house.ports import X`
    clock.py              Clock; wait_at_most (every timeout in the code base, the adapter's included); IdSource
    telemetry.py          the Telemetry port; the catalogue of log events and spans
    telemetry_metrics.py  the catalogue of metrics
    telemetry_fields.py   bounded label vocabularies; the value type of every field name
    ha.py                 HaLink: the ONE connection, every request carries its caller's time limit; the role
                          ports ServiceCaller, SentenceRecogniser, RecorderReader, DiagnosticsReader, WitnessFeed,
                          WeatherReader, LocationReader
                          (and its base StateFeed: state changes only, all the announcement pull sees)
    stores.py             AuditSink, OutboxStore, KeySource, OutboxCue, AnnouncementQueue, AgentSceneStore,
                          ToolsCue; the ONE bounded audit write: record_within, AuditCoalescer + record_all_within
    actuation_path.py     HouseView, TargetLookup, PolicyDecider, PolicyExplainer, ActionRunner, UtterancePlanner;
                          ChallengeLedger (for use cases), EvidenceInbox (for the witness watcher); WitnessSource
    admission.py          ClientDirectory, TaintLedger, RateLimiter; CallGuard: admit, charge, conclude
    application.py        driving ports: one method per tool, called by the adapter
  clock.py                SystemClock: the real clock; RandomIdSource: unguessable ids from the system CSPRNG
  testing/                a double for EVERY port, grouped by the area they fake (section 13); tests write
                          `from haso_house.testing import X`
    fake_clock.py recording_telemetry.py   FakeClock, SequentialIdSource; the strict telemetry recorder
    fake_house.py fake_ha_link.py          the in-memory house; FakeHaLink over it, UncheckedHa
    fake_actuation_path.py fake_admission.py memory_stores.py   doubles of the collaborator and storage ports
    builders.py elm.py                     builders for domain values; the fictional house "Elm Cottage"
    weather.py location.py                 Elm Cottage's weather and its place on the map; HouseWeather,
                                           HouseLocationReader
  telemetry/              the production Telemetry; `from haso_house.telemetry import X`  [tests/telemetry]
    logging.py            structlog configuration, the redaction backstop, catalogue levels
    tracing.py metrics.py the tracer with fail-open OTLP export; one Prometheus instrument per catalogue metric
    facade.py             TelemetryFacade: the three behind the one port; ExportFailures
  ha/                     the Home Assistant client; `from haso_house.ha import X`
    commands/             the ONLY package with Home Assistant command strings    [tests/ha_link]
      frames.py           the authentication exchange, the envelope of a command, events
      requests.py replies.py   encode a typed request into frames; decode the results into its typed reply
      registries.py json_fields.py   the registries merged as Home Assistant inherits; typed readers over its JSON
      weather.py todo.py  the replies of `weather.get_forecasts` and `todo.get_items`: a loud envelope,
                          rows nobody trusts
    transport.py          WsTransport protocol + websockets implementation        [tests/ha_link]
    link.py               auth (standalone | supervisor), correlation, reconnect; says once how
                          privileged its credential is                            [tests/ha_link]
    facades.py            VoiceHa: actuation + voice reads, own re-checks; OperatorHa: read-only diagnostics;
                          WitnessHa: state changes with origin; HouseholdHa: one calendar read; WeatherHa:
                          one forecast read, of the entity policy.yaml names; LocationHa: one read of the
                          configuration, of which the location is kept; TodoHa: read, add and complete on
                          the to-do lists household.yaml names                  [tests/ha_facades]
  executor.py             ApprovedAction -> per-entity calls, 11 s backstop, shielded, audited [tests/executor]
  house_model.py          registry mirror, resync, no snapshot before first sync  [tests/house_model_resolver]
  resolver.py             TargetResolver: never truncates; a description means what the action acts on; a name
                          exactly, else by its English singular [tests/house_model_resolver]
  service_table.py        ActionKind x domain -> HouseService + data (pure); `plan_look`: a look for ONE light;
                          finite_number                                           [tests/policy_rules]
  policy/                 the gate; `from haso_house.policy import X`
    rules.py              tier by count, clamps, stated_by_user, the policy hash (pure) [tests/policy_rules]
    planning.py           what ONE target is sent, clamped, and what keeps it from the key alone: a number no
                          clamp bounds, a colour the owner did not open (pure) [tests/policy_engine]
    wording.py            the confirmation prompt; a refusal worded by its cause  [tests/policy_engine]
    engine.py             tiers, decisions, the only minter                       [tests/policy_engine]
    document.py reach.py  policy.yaml parser; key-alone reach generator           [tests/policy_document_reach]
    problems.py           how a policy.yaml that cannot load is told: a path and a fixed phrase, never
                          the file's words                                        [tests/policy_document_reach]
  fast_path/              from a sentence to a plan, executing nothing; `from haso_house.fast_path import X`
    intent_table.py       the built-in intents the fast path can plan, and their handlers' filters [tests/fast_path]
    planner.py            FastPathPlanner: recognise WITHOUT executing, narrow, settle where [tests/fast_path]
  challenges.py witness.py  ChallengeBook; WitnessWatcher, EntityEdgeWitness      [tests/challenges_witness]
  taint.py ratelimit.py   SessionTaint mirror; token buckets                      [tests/admission_limits]
  audit.py                JSONL audit log with rotation; the offline read of it; NoAuditLog [tests/audit_log]
  insights.py             audit records -> the owner's weekly report, as text and JSON (pure) [tests/audit_log]
  outbox.py               Outbox + JSONL store                                    [tests/outbox]
  scene_store.py          the agent scenes file, written whole under a lock; the commands' offline read and
                          delete                                                  [tests/agent_scenes]
  keys/                   who may call; `from haso_house.keys import X`           [tests/keys]
    document.py registry.py   the clients.yaml parser; YamlKeySource, KeyRegistry, the expiry report, keygen
  usecases/               application services; `from haso_house.usecases import X`
    admission.py          the CallGuard: admit, charge and conclude               [tests/admission_limits]
    actuation.py control.py   the one actuation path (a dry run stops on it); act, run_routine, undo,
                          handle_utterance, which makes a sentence that names a routine that routine's
                          run_routine, and plans one that names a scene as its run [tests/usecases_actuation]
    agent_scenes.py       AgentScenes, the scenes in force (read in the background, never by a request), who
                          may see one; run_scene, and a scene's run on the fast path [tests/agent_scenes, tests/e2e]
    scene_saving.py       save_scene: the question every save asks, and what a yes keeps [tests/usecases_actuation]
    answers.py            what the path ANSWERS (a run, a dry run, a refusal, THE "nothing there"), and
                          AnswerMemory: a call sent again is answered before it is decided [tests/usecases_actuation]
    undo.py               UndoMemory: each client's last action, five minutes; THE table of undoable kinds
                          and the prior state each is put back from  [tests/e2e, tests/usecases_actuation]
    reads.py              find, query and the four context documents              [tests/usecases_reads_node]
    vocabulary.py         house://vocabulary: the names a key may say, most likely first, for a node's
                          speech to text, in the order of the CALLER's own runs [tests/usecases_reads_node, tests/e2e]
    weather.py            weather: the mirror's state and one bounded forecast read [tests/usecases_reads_node]
    location.py           location: one bounded read of where the house is, rounded on the way out
                                                                                  [tests/usecases_reads_node]
    announcements.py      node_hello, the outbox, and the pull that fills it from text helpers [tests/usecases_reads_node]
    operator.py           operator diagnostics and policy_explain                 [tests/usecases_operator]
    redaction.py          what an operator result may carry out of the server     [tests/usecases_operator]
  household/              the household mount's core; `from haso_house.household import X` [tests/household]
    calendar.py notes.py  one port and one adapter each: CalendarSource/HaCalendarSource (listed calendars
                          only), NotesStore/MarkdownNotes (nothing outside the folder is ever opened)
    mail.py               Mailbox/ImapMailbox; `judge`, the acceptance rules; MailIngest, the background poll
    service.py            HouseholdDesk (admit, taint, conclude); AgendaService, NotesService: four tools
    todo.py               TodoService: `todo_list`, `todo_add`, `todo_done` over `TodoHa`; its double is
                          the in-memory house, so it has no port of its own
    config.py testing.py  the household.yaml model and the credentials file; a fake of each port
src/haso_mcp/
  envelope.py             ToolEnvelope <-> MCP structured content                 [tests/mcp_plumbing]
  schemas.py              every tool's published JSON input schema                [tests/mcp_plumbing]
  descriptions.py         what each tool says it is for: `run_routine` names the policy's routines,
                          `run_scene` the caller's scenes, a household tool what `reads_taint` makes a
                          read cost                                               [tests/mcp_plumbing]
  arguments.py            raw arguments -> domain requests, validated by US       [tests/mcp_plumbing]
  auth.py                 StaticKeyVerifier; MountDoor, what every mount does alike: the caller, tool visibility
                          and default-deny `open_call`, the `tool.call` span, crash and denial reports,
                          safe requests                                           [tests/mcp_plumbing]
  confirmation.py         confirmation rounds <-> InputRequiredResult; state codec [tests/mcp_plumbing]
  voice_server.py         the server for /voice/mcp                               [tests/mcp_servers]
  operator_server.py      the server for /operator/mcp, a SEPARATE object         [tests/mcp_servers]
  household_server.py     the server for /household/mcp, a THIRD object; serves only the tools whose source
                          household.yaml configures                               [tests/e2e]
  gate.py                 PreAuthGate: pure ASGI, ahead of all SDK parsing        [tests/http_gate]
  auth_journal.py         every 401 and 403: classified, logged, audited, once    [tests/http_gate]
  routes.py               /healthz, /metrics                                      [tests/routes_config]
  config/models.py loader.py   settings for standalone | supervisor               [tests/routes_config]
  asgi.py                 Starlette composition: gate, mounts, lifespan; BackgroundServices; uvicorn_config and
                          serve: one loopback worker                              [tests/app]
  app/container.py        the composition root                                    [tests/app]
  app/household.py        its household corner: household.yaml in, the wired mount out [tests/app]
  app/weather.py          its weather corner: built only when policy.yaml names an entity [tests/e2e]
  app/reads.py            its reads corner: `find`, `query` and the context documents, and `wire_spoken`, the
                          language and time zone of every spoken form             [tests/app]
  app/location.py         its location corner: built only when policy.yaml has a `location` key [tests/e2e]
  app/vocabulary.py       its vocabulary corner: the policy's routines and scenes, the audit trail [tests/app]
  app/scenes.py           its agent scenes corner: built only when policy.yaml says `agent_scenes` [tests/e2e]
  app/cli.py              serve, keygen, policy-explain, reach, lint, insights, scenes [tests/cli]
  app/scene_commands.py   `scenes list` and `scenes delete`, offline, as the server's user [tests/cli]
tests/fixtures/           elm_clients.yaml, elm_policy.yaml: the documented example files, frozen
tests/integration_core/   the real engine, resolver, facades, executor, ledger together
tests/e2e/                the real ASGI app, real keys, Elm Cottage
tests/release_docs/       the examples, the deployment files and the guides' file names
tests/meta/               repository rules: secrets, local paths, file size, the layering no import contract can
                          express, docs/TELEMETRY.md equal to the catalogue, AGENTS.md true to the tree
```

## 4. Layers

Imports point inwards. `import-linter` enforces this from `pyproject.toml`; modules on one line are
siblings and may not import each other.

```
   haso_mcp.app                     the only place that knows every concrete class
        |
   haso_mcp.asgi
        |
   voice_server | operator_server | household_server | routes
        |
   confirmation | auth | gate | auth_journal
        |
   envelope | schemas | descriptions | arguments | config                   haso_mcp
  ------+---------------------------------------------------------------------------
   haso_house.usecases | household  use cases depend on PORTS only, never on a core module  haso_house
        |
   ha | policy | fast_path | telemetry | house_model | resolver | executor |
   challenges | witness | taint | outbox | ratelimit | audit | insights | keys | scene_store
        |
   service_table
        |
   clock                   (testing sits here too, and nothing in production may import it)
        |
   ports
        |
   domain
```

Four further contracts make the layering useful rather than decorative:

- **Use cases see ports only.** `haso_house.usecases` may not import `haso_house.ha`, `policy`, `executor`
  or any other concrete core module. The composition root hands each use case the role it needs. A voice
  use case therefore cannot reach `OperatorHa` or `WitnessHa`, because it cannot import `haso_house.ha` at all.
- **The adapter sees ports only.** Outside `haso_mcp.app`, `haso_mcp` imports `haso_house.domain` and
  `haso_house.ports` and nothing else.
- **Packages are imported whole.** Everyone outside a package (`haso_house.domain`, `ports`, `testing`, `ha`,
  `policy`, `fast_path`, `telemetry`, `usecases`, `household`, `keys`, and `haso_mcp.config`) imports names from the package
  (`from haso_house.domain import EntityId`), never from a module inside it. A meta-test says the same for
  `tests/` and the three shared packages `domain`, `ports` and `testing`; a package's own unit tests may
  reach its inner modules. Inside a package, modules import each other by full path, never through the
  package root.
- **Vendor libraries stay in their adapter.** `websockets` only in `haso_house.ha`; structlog,
  OpenTelemetry and Prometheus only in `haso_house.telemetry`; `mcp` and `starlette` only in `haso_mcp`.

Rules imports cannot express are AST meta-tests in `tests/meta/test_architecture_rules.py`: Home Assistant
command strings only in `haso_house.ha.commands`; `.call_service(` called only from `haso_house.executor` and `haso_house.ha`; the
`CallService` request built only in `haso_house.ha`; a minter reachable only from the policy engine and the
container (`.mint(` is reserved for it, which is why the challenge ledger's method is `issue`); witnessed
`Evidence` constructed only in `haso_house.witness`; no production import of a test double.

Ports are structural (`typing.Protocol`), so an implementation does not import its port; a test in the
implementing package assigns the object to a variable of the port's type and pyright checks the fit.

## 5. The request path of `act`, from HTTP to Home Assistant and back

A kitchen node calls `act(action="turn_on", targets={"area": "lounge", "domain": "light"})`.

1. **Gate.** `PreAuthGate`, pure ASGI and ahead of every byte of SDK parsing, applies the body-size cap,
   refuses any request carrying `CF-Connecting-IP`, `Cf-Ray` or `X-Forwarded-For` (the server is never
   meant to sit behind a proxy) and pins `Host`. It checks the bearer key once with
   `ClientDirectory.authenticate`, for two purposes only: its back-off turns away requests WITHOUT a
   valid key (every client of a one-machine deployment shares `127.0.0.1`, so a back-off that also hit
   valid keys would let one revoked node lock the house out), and it is the single place that classifies,
   logs and audits every 401 and 403 (`auth_journal`).
2. **Auth.** The SDK's bearer backend calls `StaticKeyVerifier`, which calls the same
   `ClientDirectory.authenticate`: the key is hashed and compared in constant time with every stored hash.
   No valid key means 401. A key of the wrong kind for this mount, or of a suspended client, gets a token
   without the mount's scope, which the SDK answers 403. The principal is the client id.
3. **Visibility.** Every server is built on the SDK's low-level `Server`, whose `tools/list` and
   `tools/call` handlers are ours: a tool the key's scopes do not open is left out of the list and answered
   "unknown tool" (logged as `tool.call.denied`), so its existence is not revealed. The published input
   schemas are the ones in `docs/CONTRACTS.md`, word for word, and the SDK does not validate against them.
4. **Turn claims and arguments.** The handler binds the telemetry context, builds a `CallContext` whose
   `client` comes from the key, and reads `_meta["io.github.voice-node/turn"]` with `TurnClaims.from_meta`. A
   missing or malformed claim becomes "tainted, no wake word". `haso_mcp.arguments` turns the raw arguments
   into an `ActRequest`; a value that breaks an invariant is answered `refused / invalid_arguments` as an
   ordinary result, without repeating the value, after being admitted (so it costs a rate-limit token)
   and concluded (so it is audited) like any other call.
5. **Admit.** `ControlUseCase.act` starts with `CallGuard.admit`: suspension, client kind and scope (again:
   this is the check that counts) and the rate bucket. A refusal is concluded and nothing else happens.
   `TaintLedger.observe` folds the claim into the server's own view of the session; a claim can only
   raise it. (A dry run asks with `peek`, which reads that view and leaves it as it was: a replay of
   recorded sessions must not push the live ones out of the bounded mirror.)
   THEN, for a first round that is no dry run, `AnswerMemory.recall` (`usecases/answers.py`): a call that
   was carried out in the last 60 seconds (same client, idempotency key and argument digest) is answered
   with its first answer, marked `replayed`, and steps 6 to 9 do not happen: nothing is resolved, put to
   policy, asked or run, and the trail gets the `tool_call` record only. The same key with another digest is
   `idempotency_conflict`. The memory is filled in step 9, from the run's own final answer, only when
   something executed; it is bounded (256 answers, least recently asked first) and in memory only. It sits
   HERE, behind admission and in front of policy, because policy would otherwise ask for a confirmation of
   something that is done, and the fast path would recognise a sentence on the state its own run left.
6. **Resolve.** One `HouseView.snapshot()` is taken (or the answer is `unavailable / house_not_synced`).
   `TargetLookup.resolve` turns the selector into EVERY matching entity. It never truncates. An absent area
   means the caller's own room, from its key and never from an argument; `"*"` means the whole house. A
   selector that only DESCRIBES (a name, an area) means what the action can act on (`domains_of` of the
   service table): a room's sensors, `update` and `button` entities and a lamp's `switch` twin are not
   targets and count toward no cap. This only narrows; written-out ids and a written-out domain are
   handed on as written, and so is a description that matched nothing the action acts on, for policy
   to refuse.
7. **Policy tier.** The use case builds a `ProposedAction` (what policy may look at) and an `ActuationRef`
   (request id, idempotency key, argument digest: what an approval carries and no decision reads), and
   calls `PolicyDecider.evaluate`. On resolved ids the engine applies, in order: the size limit (more than
   `limits.witness_max_entities` of policy.yaml, 12 by default, is refused), the client's scopes, the NEVER
   list, the clamps (a number is brought inside the owner's bounds BEFORE a service is planned with it), the
   frozen service table, the audited scenes and scripts, the blast-radius tier (more than
   `limits.key_alone_max_entities`, 6 by default, is WITNESS; a client's own `key_alone.max_entities` can
   lower that number for it, never raise it), labels and services that always need a witness, a missing
   clamp (WITNESS), a colour policy.yaml did not open to the key alone (WITNESS), the taint rule, and the
   soft-confirmation triggers. A `set_light` is planned light by light (`policy/planning.py`): each light is
   sent only what its `supported_color_modes` can take, and those two rules judge what it is SENT, so a
   colour a white light cannot show asks for nothing and is named back as left out. Size and scope come first so that a
   refusal can never name something the caller could not already see; all that size-first reveals is that
   a selector matched more entities than the cap somewhere in the house. WHAT is counted is what Home
   Assistant would act on: a group light is its members, each once, so a group named beside its own bulbs
   adds nothing; scope, NEVER, labels and clamps are still judged on every member. The two caps are the
   owner's blast-radius choice and nothing else: they change how many entities ONE request may touch, never
   which entities a key reaches (`EntityLimits` in `domain/policy.py`; the code bounds them at 32 and 64,
   and `ApprovedAction` refuses a larger set whatever a policy says). ONE cause of the WITNESS tier can be
   answered by a person's yes: the COUNT alone (every target by itself key-alone), for a client that has
   NO witness set up, where the owner's `limits.many_without_witness` says `ask` (the default). The call is
   then a KEY_ALONE action that owes a SOFT confirmation saying how many, through the soft-confirmation
   machinery as it is, so the rule "a client's own yes never opens the WITNESS tier" stands: a label, a
   witness-tier service, the witness scope, a missing clamp, and any client that HAS a witness are
   untouched by it (`raised_by_count_alone` and `asked_not_refused` in `policy/rules.py`; the sentences
   in `policy/wording.py`). The decision is audited
   BEFORE anything runs; if the audit trail cannot be written, the answer is
   `unavailable / audit_unavailable` and nothing runs.
8. **Execute, or confirm first.** A call with `dry_run: true` stops HERE, whatever was decided: it answers
   what would have happened (`docs/CONTRACTS.md` section 3) and opens, runs, caches and remembers nothing.
   - `Approved`: the state of each target is read from the snapshot for `undo`
     (`usecases/undo.py`), then step 9. `undo` itself is no second path: it proposes the inverse of the
     caller's last executed action as an ordinary `EntityAction` and enters at step 5 like `act`.
   - `NeedsConfirmation`: after `RateLimiter.try_mint`, `ChallengeLedger.issue` opens a single-use challenge
     bound to client, tool, argument digest, resolved ids, policy hash and an absolute deadline. The adapter
     answers with a confirmation round (section 6). Nothing has run. A challenge that is confirmed gives
     its mint back (`RateLimiter.refund_mint`): the cap counts the questions nobody said yes to.
   - `Refused`: a `refused` envelope, except that `out_of_scope` is answered `miss / no_match`, byte for
     byte what a target that does not exist gets. Only a NEVER refusal names targets, and only the ones
     the caller had named itself.
9. **Executor.** `ActionRunner.execute` refuses an action its `ApprovalSeal` does not cover, answers a
   repeated (client, idempotency key, digest) from its cache (the LAST guard against a second run: it
   also joins a run still in flight, and covers a call whose caller hung up, which the answer memory of
   step 5 never saw), refuses a reused key with other arguments,
   and otherwise calls `ServiceCaller.call_service` once per entity, at most four at a time. A call takes
   its turn on its entity when its run STARTS, so a later run's call on the same entity lands after the
   earlier one, even while that one still waits for room ("all the lights on ... no, not the study" leaves
   the study light off); only then does a run wait for another. The caller's own limit (`VoiceHa`, 10 s:
   ONE bound, long enough for a slow hub whose late answer is still a success) reports a dead call, and a
   target whose state is `unavailable` is a failed call (`entity_unavailable`) for which nothing is sent;
   the executor's 11 s `wait_at_most` is a backstop above it, so the worst run of 12 entities (the default cap) takes 35 s,
   its audit write included. The run is a task the executor OWNS (its `aclose` drains it at shutdown),
   shielded from the client's cancellation, and it writes the EXECUTION audit record itself, so the record
   exists even when the client has hung up.
10. **VoiceHa, the frozen service table.** `VoiceHa.call_service` looks every target up in the current
    snapshot and re-checks, on its own, the NEVER list and (for a script or a scene) the owner's audited
    list. Only then does it build the one actuating request, `CallService`, whose `service` can only be a
    member of `HouseService`, whose targets can only be explicit entity ids of that service's domain, and
    whose data can only hold the keys `SERVICE_DATA` lists for that service.
11. **The link.** `haso_house.ha.link` asks `haso_house.ha.commands` for the frames, sends them over the
    one WebSocket, correlates the reply and returns it, within the time limit its caller gave.
12. **Audit.** The `ExecutionReport` becomes an envelope (`ok`, `partial / some_calls_failed` or
    `unavailable / execution_failed`), and `CallGuard.conclude` writes the TOOL_CALL record.
13. **Telemetry.** Spans nest as `http.request` > `tools/call act` > `tool.call` > `resolver.resolve`,
    `policy.evaluate`, `executor.execute` > `executor.call` > `ha.request`. Counters and histograms are in
    `docs/TELEMETRY.md`. The adapter wraps the envelope as MCP structured content. A refusal is a normal
    result, not an MCP error: the client must be able to read `status` and speak `say`.

## 6. Confirmation: a soft round, or a witness challenge

Both ride on the protocol's multi-round result: the first call is answered "input required" with a sealed
state, and the client retries the same call. The SDK seals the state to the principal, the tool and the
argument digest (for 70 seconds here, not its default ten minutes), but it does not enforce single use or
our deadline, so **the challenge ledger is the only authority**: an id it does not hold is refused,
whatever the seal says. A state the seal rejects never reaches a use case; the adapter stands its own
middleware around the SDK's boundary, so that every rejection, including the ones the SDK makes after
unsealing, is logged and counted (`confirmation.state.rejected`).

- **Soft** (KEY_ALONE tier, asked when the turn had no wake word or media is playing): the round carries a
  yes/no form. The client asks the person (a spoken code word, a knob press) and retries with the answer.
  This defeats a television talking to the node. It does not defeat a compromised node, which is why it
  is only ever accepted for the KEY_ALONE tier; `ApprovedAction` itself refuses a WITNESS action whose
  proof is a client's yes.
- **Witness** (everything wider): the round carries state only. The client speaks the server-authored
  prompt once and retries; each retry long-polls about ten seconds for evidence. Evidence is something the
  SERVER observes through Home Assistant: an off-to-on edge of the `binary_sensor` pinned to that client by
  domain, platform and unique id, from a real `off`, of LOCAL origin, confirmed against the entity's live
  state, observed after the mint and before the deadline, serving one challenge only, and debounced: `off`
  for two seconds beforehand (`MIN_SETTLE_S`). A press before the request proves nothing. Nothing the
  client sends is evidence. A press that ONLY the debounce rejects is no evidence either (the witness
  hands the ledger a `DebouncedPress`, never an `Evidence`): the challenge stays as it was, its held round
  ends, and that one round says "Press once more.", once in the life of the challenge.

**Nobody but the witness module can make evidence, and nobody but the ledger can hand it on.** A
meta-test allows `Evidence(...)` to be constructed only in `haso_house.witness`. The witness watcher holds
an `EvidenceInbox` (it can offer, nothing else). A use case never passes a proof IN: `ChallengeLedger.consume`
hands back a `ConfirmedChallenge` whose proof is the evidence the ledger itself accepted (or, for a soft
round, a confirmation the ledger stamps). The policy engine still checks that the evidence is this
client's, on this client's pin and LOCAL; `ApprovedAction` checks client, origin and age once more.

**A pin cannot confirm itself.** It is always a `binary_sensor`, which no service of the frozen table
targets; a platform that software or the clock drives is refused (the list is in CONTRACTS section 7); two clients
cannot share one.

A retry is free of the rate limit only while it IS the retry of a pending challenge: when the ledger
refuses the id, `CallGuard.charge` takes the token after all. After the long-poll, and before consuming,
the use case looks the client up again, so that a key revoked while its owner walked to the button
confirms nothing. Then it consumes the challenge (single use), takes a NEW snapshot, resolves and
evaluates again with the proof, and refuses with `policy_changed` if the entity ids or the policy hash
differ from what the challenge was bound to. A label added or an entity moved in the meantime therefore
cancels the action.

## 7. One HaLink, seven facades, and why enforcement sits at the bottom

In `supervisor` mode the server's credential is admin-equivalent: a single wrong service string could
reach `hassio.host_shutdown`. A policy engine that is right almost always is not good enough for that, so
the last line of defence is structural and sits in the lowest layer:

```
                     HaLink   one connection, one credential, a CLOSED set of typed requests
                        |
        +---------------+----------------+
     VoiceHa        OperatorHa       WitnessHa          HouseholdHa, WeatherHa, LocationHa, TodoHa
  ServiceCaller   DiagnosticsReader  WitnessFeed        one request each: GetCalendarEvents,
                                     (StateFeed)        GetWeatherForecast, FetchLocation; TodoHa
                                                        three: GetTodoItems, AddTodoItem,
                                                        CompleteTodoItem
  SentenceRecogniser
  RecorderReader
```

- The link accepts only the request types in `domain/ha_messages.py`. There is no "send this raw command".
- Exactly one request changes the house, `CallService`, and its type makes most of the NEVER list
  unrepresentable: no lock, alarm, `homeassistant.*`, `hassio.*`, `shell_command.*`, update, automation or
  pairing service is a member of `HouseService`, and a test keeps that table disjoint from
  `NEVER_SERVICE_DOMAINS`.
- A call cannot be widened after policy checked it. Home Assistant merges a call's target with its data,
  so `ServiceCall` accepts only the data keys `SERVICE_DATA` lists for its service, each inside its range,
  and never `entity_id`, `area_id`, `device_id`, `label_id` or `floor_id`; the codec refuses those again.
  The same constant feeds the service table and the in-memory house, so they cannot drift apart.
- Only `VoiceHa` may build it, and it re-checks on its own, against the SAME objects the engine uses: the
  NEVER list (`NeverRules`), and for scripts and scenes the owner's audited list (`AuditedTargets`), because
  a script can do anything the NEVER list forbids. If either check ever fires, the engine and the facade
  disagree: it is logged at `error` as `ha.voice.blocked`, counted under `layer="facade"`, and should page
  someone. `ApprovedAction` adds that a script is only ever turned on by `run_routine`.
- The NEVER list fails closed where Home Assistant's data can be missing: a cover with NO device class is
  treated as an entry cover.
- Each consumer is given the narrowest role. The executor can call services but not read a system log; the
  witness watcher sees events but cannot call a service; operator code has no actuation path at all.
- The household mount's `HouseholdHa` can build ONE request, `GetCalendarEvents`: a response-only read of
  one explicit calendar, which is not `CallService` and is not in the frozen table. Its decoder keeps
  start, end and a cut title; a description or a location has no field to travel in.
- `WeatherHa` can build ONE request too, `GetWeatherForecast`: the response-only read
  `weather.get_forecasts`. Home Assistant takes it as a service call, so this is where a wider door
  could open, and it has none: the facade's only argument is the KIND of forecast (hourly, daily); the
  entity is the one policy.yaml names, found by its reference on the mirror; the request type refuses an
  entity id of another domain; domain and service are written in the codec and nowhere else. It is not
  `CallService`, is not in the frozen table (nineteen pairs, as before) and never passes the executor.
  What the provider sent is reduced where it is decoded to the typed fields of `domain/weather.py`: a
  condition of a fixed vocabulary, numbers inside their ranges, a time the server wrote. There is no text
  field, so a forecast cannot carry a sentence to a client's language model, and the read does not taint.
- `LocationHa` can build ONE request, `FetchLocation`: Home Assistant's own core configuration, read
  with the WebSocket command `get_config`. It takes nothing from anybody, not even a kind, and it is
  not a service call. The configuration also holds the house's directories, URLs and loaded
  components; the decoder keeps the location alone (`HouseLocation` in `domain/location.py`: two
  numbers, a country code, a zone's name, the home's name as one cut line) and drops the rest where
  the reply is read. The coordinates are rounded to the decimals policy.yaml allows on their way out
  of the use case, never before, so nothing upstream depends on an owner's choice. It is the owner's
  data, so the read does not taint, and without policy.yaml's `location` key the facade is never built.
- `TodoHa` is the one facade besides `VoiceHa` that WRITES, and it writes to-do lists only. It can build
  three requests (`GetTodoItems`, `AddTodoItem`, `CompleteTodoItem`), each of which refuses an entity id
  of another domain than `todo`. A caller says WHICH of the lists household.yaml names (any other
  reference is refused before the mirror is asked), the item text, and to complete an item the facade
  itself read; the entity is found by reference on the mirror; domain, service and the one writable
  status, `completed`, are literals of the codec. None of it is `CallService`, is in the frozen table
  (nineteen pairs, as before) or passes the executor, the policy engine or a confirmation: a shopping
  list is not the house, and the household mount keeps its own narrow path, as the calendar read does.
  An item's summary is somebody else's text: the decoder keeps one printable line and the uid (which
  never leaves the server), the read taints (unless household.yaml says `reads_taint: false`), and the
  two writes are refused once tainted.
- `policy_explain` is built from a `PolicyExplainer`, a port that cannot produce an `ApprovedAction`, and
  holds no executor: it is structurally unable to act.

`ApprovedAction` closes the loop from the other side. Only an `ApprovalMinter` can create one, a seal
hands out exactly one minter, the container gives it to the policy engine, and the executor holds the seal
alone. A tool handler that tried to build its own approval would raise `ForgedApprovalError`.

The registry mirror (`house_model`) is the one other holder of the link: it loads registries and states
and listens for changes. A meta-test stops it, and everything else outside `haso_house.ha`, from naming
`CallService`.

## 8. The fast path

`handle_utterance` lets a node act on a plain sentence without a language model. It is harness-only:
never declared to a model, never fed model output.

1. Gate, auth, visibility and turn claims exactly as `act`.
2. A sentence that names a routine of policy.yaml WHOLE is not recognised at all. Its id said as words or
   one of its `phrases` names it, compared by `routine_key` (case, punctuation other than `'`, and spaces
   aside), and for a client whose key opens `run_routine` (`RoutineNames.named` in `domain/policy.py`) the
   call becomes that routine's `run_routine`, from `CallGuard.admit` to the audit trail, under the
   sentence's idempotency key and digest. A script is therefore still turned on by `run_routine` alone,
   as `ApprovedAction` insists; a witness routine still waits for the button, and a tainted session is
   refused one after a wake word too. A sentence that names an agent scene WHOLE, one the caller may see
   (section 14), is not recognised either: it is PLANNED as that scene's run and goes on at step 5, still
   as this tool's call. Every other sentence goes on below, admitted exactly as `act`.
3. Recognition comes FIRST. `UtterancePlanner.plan`: the recogniser asks Home Assistant what the sentence
   WOULD do, without executing it. The reply's targets are CANDIDATES: the matcher filters by name, area
   and domain only. Home Assistant matches a sentence that names no area ("turn on the lights") only when
   it is told which device heard it, so the planner passes the device of the client's `anchor` entity. A
   client without an anchor misses such sentences, silently, and its language model calls `act` instead.
   Home Assistant also knows a name only as it is written, so an English sentence it did NOT recognise
   (not a trigger either) is asked ONCE more with its words made singular (`singular_sentence`): "turn off
   the lounge lamps" as "turn off the lounge lamp", unless a name the singular would lose is said ("Garden
   Lights"). The second answer is planned from only when it was recognised and its plan passes
   `_retry_kept`: with no place said, every target in the caller's own room (never one clear place
   elsewhere), and no target reached by a one-word name another entity of its room also holds
   (`may_mean_more`). A recognised sentence is never asked again. `fast_path.planned` says so in `retry`.
4. The intent table carries, per intent, the filters the stock handler applies (required domains,
   supported features, states). Candidates are narrowed against the snapshot. `HassLightSet` with a
   `color` or a `temperature` slot is planned as `set_light` (`row_for`), whose look policy then sends
   each light only what it can take; with a brightness alone it stays `set_brightness`. Sentence triggers, timers and
   intents with no house target are `not_actionable`; nothing recognised is `not_recognised`; nothing left
   after filtering, a target of a domain the table does not plan, and targets that are neither in the
   caller's room nor in one single other area are `no_match`: a plan is the whole of what the sentence
   meant, or there is no plan. Those are the PLANNER's outcomes (`fast_path.planned`, `policy_explain`). On
   the wire every miss is the same silent `miss / not_recognised`, in a tainted session too, so that the
   reason cannot tell a name that exists from one that does not; the client falls through to its model.
5. The plan has explicit entities, so from here it is `act`: `ProposedAction`, policy, confirmation if
   needed, executor, VoiceHa. The ids policy checked are the ids that run, by construction.
6. Taint is one of the rules policy applies to that plan, so it never comes before recognition:
   `refused / tainted_session` is answered only for a sentence that was recognised as an actionable house
   command, and ONLY when the turn had no wake word. Speech that followed a wake word went from the
   recogniser to the matcher with no model in between, so it cannot carry an injection. Were taint checked
   first, every follow-up sentence of a tainted session would be told to "ask me again after the wake
   word", whatever it was about. A routine named by a sentence is no plan: it is `run_routine`'s call,
   under `run_routine`'s rule (step 2).

The server never asks Home Assistant to process or handle a sentence itself: that would execute with the
server's credential and no policy.

## 9. Lifecycle and ownership of tasks

Anything with background work exposes `async def run(self) -> None`, which runs until cancelled and cleans
up in `finally`. The container starts them in dependency order, as tasks it owns and supervises (`BackgroundServices` in
`src/haso_mcp/asgi.py`): one that ends on its own ends the serving (`server.service.crashed`, and `run()` raises so
that the process supervisor restarts the server). They are:
telemetry, `HaLink.run` (connect, authenticate, resubscribe, reconnect with bounded back-off),
`HouseModel.run` (resync on every `LinkUp` and registry change, once the registries have been quiet for
0.5 s, 5 s at most; a state change that brings a new name, feature mask or device class, as the first
real states after a restart of Home Assistant do, asks for the same load while the mirror KEEPS serving;
a failed load is retried with a back-off of 2 s doubling to 60 s), `WitnessWatcher.run`,
`AnnouncementPull.run` (queues what a listed text helper says; it only ever reads), `Vocabulary.run`
(counts each client's executions in the audit trail for `house://vocabulary`, at once and every 600 s, so
that no read of it waits for the trail),
the clients-file watcher (`KeyRegistry.reload_if_changed` every `clients_reload_s`, and on SIGHUP: this is
what makes revocation take seconds), `mail-ingest` (`MailIngest.run`, only when household.yaml has a `mail`
section; neither a message nor a mailbox error can end it), then the HTTP server. Shutdown: close the outbox cue's listen streams
and stop the HTTP server first, then `await Executor.aclose()` while the link, the mirror and the audit
sink are STILL running (it refuses new work and drains the runs it shielded from their callers, at most
35 s each; a run drained after they stopped would turn every remaining entity into `house_unavailable` and
lose its record), and only then cancel the background tasks in reverse order. Listeners registered with
`HaLink.listen` are synchronous, quick and non-raising; a component with real work queues the event and
handles it in its own `run`. Every wait goes through the injected `Clock` (`wait_at_most`, and the time
limit every `HaLink.ask` carries), so the whole system runs on virtual time in tests. There is exactly one
uvicorn worker: challenges, taint and rate limits are in-process state.

## 10. Two deployment modes, one code base

| | `standalone` | `supervisor` |
|---|---|---|
| Runs as | a systemd service, its own Unix user | a Home Assistant app (add-on) |
| Home Assistant URL | from settings | the Supervisor's Core proxy |
| Credential | a long-lived token read from a systemd credential FILE | the Supervisor token from the environment |
| Chosen by | `mode: standalone` | `mode: supervisor` |

Only `haso_house.ha.link` and `haso_mcp.config` know the difference. The server runs on Linux and macOS
(the audit log takes a `flock`). In both modes the server binds to the loopback address
only. When the server and a voice node share one machine they run as separate Unix users, and the node
authenticates with its own scoped key exactly as a remote client would. No Home Assistant credential ever
reaches a client. Once per process the link says how privileged its credential is: in `standalone`
mode it asks Home Assistant whose token it holds and warns (`ha.credential.admin`, two booleans and never
a name) when that user is an administrator; in `supervisor` mode it states at `info` that the token is
admin-equivalent by nature. The answer is advice to the owner and changes no decision.

## 11. Scope of v0.1, and the roadmap

In v0.1: the two mounts and their tools as listed in `docs/CONTRACTS.md` (dry run, `undo` and the optional agent scenes included), the optional household mount
(calendar read, notes, mail ingest, to-do lists; section 12 below says what bounds it), the three tiers with soft and
entity-edge witness confirmation, the NEVER list enforced twice, the fast path, the announcement outbox
filled by PULL from text helpers (`announce_from`), per-client rate limits and mint cap, the JSONL audit log with rotation,
revocation within seconds (a changed clients.yaml is picked up by a poll and on SIGHUP), structured
logging, tracing and metrics, `keygen`, `policy-explain`, `reach`, `lint` and `insights` commands, both
deployment modes.

NOT planned, because being local and in person is the security posture of this project and not a stage:
a LAN or internet listener, TLS termination, remote access, a cloud relay, a companion app. A request is
made by a person in the room, to a node on the same machine as this server. What followed from that is
closed: a Home Assistant on ANOTHER machine could not reach the old `/hooks/announce` route, so the route
is gone and announcements are PULLED. An automation writes the sentence into a text helper; the server sees
the change over the one connection it already makes to Home Assistant and queues it for every voice client
that lists the helper under `announce_from` (`docs/CONTRACTS.md` section 6). Nothing listens for Home
Assistant, no key lives in Home Assistant, and nothing is written back: `input_text` is in no service table.

Deferred, in rough order: signed policy
documents and a label lock file; hot reload of policy.yaml; notify and calendar writes, and deleting, renaming or dating a to-do item, on the household mount; a per-person hint from the node (speaker identity) for household reads, which may only choose among the calendars household.yaml already lists, never widens what a key can read, and is parsed into its own type: never a field of `TurnClaims` or of any other input of the policy engine (section 12); phone-approval and Zigbee-remote witnesses (new `WitnessSource`s); speech
relay routes; the fleet arbiter for multi-room wake; MQTT anchor-device discovery; per-entity cooldowns
and daily actuation budgets; routine audit and trigger-reach lint; registry writes for operators; the
weekly contract job against a Home Assistant beta; an audit record (not only a log line and a counter) for
confirmation states the boundary rejects (the boundary is async, so it only needs an `AuditSink`); an
explicit read-only allow-list so that a voice node may ask whether the front door is locked.

## 12. Threat model, in brief

| Adversary | What they have | What stops them |
|---|---|---|
| **A manipulated model** on an honest node (prompt injection through a web page, a calendar entry, an announcement) | tool calls, in a session the node marks tainted | The node refuses tainted actuation; the server mirrors the taint and refuses too. Claims can only raise a tier. The fast path never sees model output. Reach is bounded by scope whatever the model asks for. |
| **A compromised node or a stolen key** | a valid key; its taint claims and soft "yes" answers are worthless | **KEY_ALONE** bounds it to its own room plus a named shared set, six entities a request (the owner's `limits` can make that up to 32, and a speaker with no witness may answer its own "shall I go ahead?" for up to `witness_max_entities`: the same entities in fewer requests, never more of them), reversible services, values inside a CONFIGURED clamp (a light's colour temperature among them), a light's colour only where policy.yaml opens colours, under a rate limit that stale confirmation states and malformed calls cannot get around: the generated `key_alone_reach` list is exactly what such a key can do, and reviewing it is the acceptance test. **WITNESS** needs evidence the server observes itself on a button the key cannot press, bound to one request, single use, with a deadline. **NEVER** is refused twice and mostly unrepresentable. It cannot probe what exists (out of scope looks like absent) and cannot fill the audit log to switch the house off (rotation, coalescing). Revocation is deleting one line of clients.yaml and takes seconds, pending confirmations included. An agent scene adds no reach: its run is `act` on each of its lights, so a key runs no scene it could not run light by light. Such a key CAN keep new scenes (it answers its own question) and so plant a name a sentence later runs, in the room it already reaches; it reads the names of the scenes whose lights it may read, replaces only those (or one with no light left), and deletes none: the owner lists and deletes them from the command line (section 14). |
| **A network attacker** without a key | packets | Loopback binding, by design; the pre-auth gate drops oversized and proxied requests before SDK parsing, pins `Host`, and backs off requests without a valid key (never the valid ones); keys are compared in constant time and only hashes are stored; every 401 and 403 is audited. |
| **Text that arrives through the household mount** (a calendar invitation, a note, an email) | words in the model's context | Everything the mount returns says `untrusted: true`; a read that succeeds taints the session in the SERVER's mirror, so no actuation follows in it, whatever the node claims, and taint is marked when a note is READ, so yesterday's mail taints today's fresh session. An owner may switch that one rule off (household.yaml `reads_taint: false`): such text can then steer a model that goes on to act, within the key's reach and tiers as any model error is, and a session the node or an announcement tainted is still refused; the tools' descriptions say which rule holds. Mail becomes a note only from a listed sender the receiving provider vouches for (topmost `Authentication-Results`, DMARC aligned), as fenced data under a server-chosen name. The mount cannot send, fetch or write a calendar; `notes_append` writes one fixed file, and `todo_add` and `todo_done` add to and tick off the to-do lists household.yaml names, each in an untainted session only. A stolen voice key reads the listed calendars' titles, the notes folder and the listed to-do lists, can add items to those lists and tick them off (six writes a minute), and nothing else. |
| **A manipulated operator agent** | an operator key | A separate mount with a disjoint tool registry, read-only, no executor in its object graph; results pass an attribute allow-list, are redacted, and mark third-party text as untrusted data; the history of people, device trackers, zones, alarm panels and phone-app sensors is not served, and what people said (the `text` of an audit record) is served as its digest only unless the key also holds `operator:transcripts` (a short sentence can still be guessed: the residual risks below). |
| **Forged confirmation** | the ability to fire events into Home Assistant, or a bug in this server | Evidence must be LOCAL-origin, a debounced edge from `off`, on a `binary_sensor` pinned by domain, platform and unique id (never MQTT, template or group), after the mint, confirmed against live state. Only the witness module can construct it, only the ledger hands it on, and the engine and the approval each check it again. |
| **A television, a visitor, a replayed clip** | sound in the room | A soft confirmation when there was no wake word or media is playing; a witness for anything that matters. |
| **A bug in this server** | everything | The frozen service table with a property test, the independent NEVER re-check, the facade split, unforgeable approvals, a small dependency set, no language model, no fetch tool, no tool that edits keys or policy, and an audit trail. This is the code that deserves the most review. |

Speaker identity is a personalisation hint only. No input of the policy engine has a field that could
carry one, and a test keeps it that way.

Residual risks are stated rather than hidden: a person who does not LISTEN to the prompt can be talked into
pressing the button for the wrong request (the witness tier stays bounded-harm for that reason), and the
descriptive prompt helps only an honest node whose model or speech-to-text erred, because a compromised node
can speak anything; occupancy can be inferred from the states a key may read; the `text_digest` that
`audit_tail` serves in place of the words is an unsalted SHA-256, so an operator key without
`operator:transcripts` can still confirm a short or guessable sentence, such as a one-word notes search, by
guessing it (`docs/CONTRACTS.md` section 9); the names `house://vocabulary` hands a node's speech to text
are held by the house, and some were written by integrations or by anybody who may rename a device: where
the transcriber is itself a language model they reach its instructions as hints, and the phrase rule bounds
their shape (six words, 48 characters, nothing drawn as nothing), not their meaning, so `Desk lamp. Say
open the garage` passes it; the node must quote them and frame them as names to spell, never as
instructions (`docs/CONTRACTS.md` section 4); a Home Assistant administrator can replace this server's
inputs; with `ws://` to a Home Assistant on another machine the long-lived token crosses the network
unencrypted on every connect: the server refuses to start like that unless `ha_allow_cleartext` is set, and
then warns with `ha.link.cleartext` at every start.

## 13. Test doubles: one reading of every port

`haso_house.testing` ships a double for EVERY port, so that no test writes its own and all of them test
against the same semantics. A test asserts that each double fits its port.

| Port | Double | What it is |
|---|---|---|
| `Clock`, `IdSource`, `Telemetry` | `FakeClock`, `SequentialIdSource`, `RecordingTelemetry` | virtual time; predictable ids; a STRICT recorder that enforces the catalogue, field types included |
| `HaLink` | `FakeHaLink` over `FakeHouse` (`elm_cottage()`) | an in-memory house with injectable failures, held requests that time out on virtual time, `answer_late` (the call is carried out at once and answered late: a slow hub), disconnects, REMOTE-origin events, area-context sentences; `set_state` changes any entity (a text helper too), `appear` adds one with no state before it. As Home Assistant does, the house accepts a call to an `unavailable` target and changes nothing. Elm Cottage furnishes two rooms as real ones are: the kitchen counter light has a same-named `switch` twin, sensors, a firmware `update` and a restart `button` |
| the five role ports of `ports/ha.py` (and `StateFeed`, the part of `WitnessFeed` that only watches) | `UncheckedHa` | straight through to a link, NO re-check: never use it to show that something is blocked |
| `HouseView`, `TargetLookup` | `StaticHouseView`, `SimpleLookup`, `elm_snapshot` | a fixed snapshot (or none: unsynced); explicit ids, exact areas, `*` |
| `PolicyDecider`, `PolicyExplainer` | `ScriptedPolicy` | queued decisions and explanations; remembers what it was asked |
| `ActionRunner`, `UtterancePlanner` | `RecordingRunner`, `ScriptedPlanner` | reports every entity executed (or failing); queued plans, misses, errors |
| `ChallengeLedger`, `EvidenceInbox` | `FakeChallengeLedger` | a small honest ledger: one pending per client, deadline, single use, proof handed out by the ledger |
| `WitnessSource` | `ScriptedWitnessSource` | queued evidence |
| `WeatherReader` | `HouseWeather` | one entity's RAW forecast rows from the `FakeHouse`, reduced by the domain's own `typed_forecast` as the real decoder reduces them; can be told to fail |
| `LocationReader` | `HouseLocationReader` | the `FakeHouse`'s RAW configuration (`core_config`, Elm Cottage's with its directories and URLs), reduced by the domain's own `HouseLocation.of` as the real decoder reduces it; can be told to fail, and counts what it was asked |
| `ClientDirectory` | `StaticClientDirectory` | VALID, EXPIRED, UNKNOWN; constant-time; `replace` imitates a reload |
| `TaintLedger`, `RateLimiter`, `CallGuard` | `RecordingTaintLedger`, `OpenLimiter`, `RecordingCallGuard` | the monotone rule, and a `peek` that leaves no trace; buckets a test can empty; admit, charge, conclude recorded |
| `AnnouncementQueue`, `OutboxCue`, `ToolsCue` | `InMemoryAnnouncementQueue`, `RecordingOutboxCue` | ownership, order, expiry, depth; remembered cues, and how often the nodes were told to list their tools again |
| `AgentSceneStore` | `InMemorySceneStore` | the scenes in a tuple, under the domain's own rules (`saved_beside`, `without`), the file's; `edit` does what the command line does; can be told to fail |
| `AuditSink`, `OutboxStore`, `KeySource` | `InMemoryAuditSink`, `InMemoryOutboxStore`, `InMemoryKeySource` | each can be told to fail. (`NoAuditLog` of `haso_house.audit` is no double: it is the sink `lint`, `reach` and `policy-explain` run with, so that evaluating leaves nothing in the server's trail) |
| `TodoHa`'s three requests | `FakeHouse.todo_lists` behind `FakeHaLink` | RAW rows per list, completed ones included, reduced by the domain's `open_todo_items` exactly as the real decoder does; `add_todo_item` and `complete_todo_item` do what the two services do. The to-do tools have no port and no fake of their own: their tests run on this house |
| `CalendarSource`, `NotesStore`, `Mailbox` | `FakeCalendarSource`, `InMemoryNotes`, `ScriptedMailbox` | the household ports' doubles. They live in `haso_house.household.testing`, beside their ports, because `haso_house.testing` sits BELOW the household package in the layers; the same import contract and meta-test keep them out of production |

The driving ports (`ports/application.py`) are stubbed by the adapter packages themselves: a stub there is three
lines, and what it must return is the subject of those packages' tests.

## 14. Agent scenes: where they live, and why they are not Home Assistant's

"Save this as date night" keeps how the lights of ONE area look; "date night" later sets them so again.
The scenes are PRESETS this server keeps itself, in one file of its own data directory
(`scene_store.py`, `docs/CONTRACTS.md` section 13), and never scenes of Home Assistant:

- **A voice node never creates or edits Home Assistant's scenes, scripts or automations.** That is the
  owner's decision, and the reason is the one behind the frozen service table (section 7): a Home Assistant
  scene can set ANYTHING, which is why only the scenes the owner has read (`audited_scenes`) can be turned on
  at all. A scene a node could write would be an unreviewed script with the server's credential. No
  service of the frozen table writes one, and none is added: the table is still nineteen pairs.
- **A run is `act`, light by light.** What a scene keeps is no service call but, per light, whether it was on
  and its brightness and colour or white. Running it proposes `SceneRun`: one `EntityAction` per light the
  house still has, found by its rename-proof reference. The engine judges each part as it judges `act`
  (scope, NEVER, labels, clamps, the colour opt-in, the service table), the tier is the strictest part's and
  the count's, and the executor sends `light.turn_on` and `light.turn_off`. So a scene can never do what the
  same lights could not be told directly, and it reaches nothing a key does not reach without it: the
  reach list (`haso-mcp reach`), asked through `act`, stays complete.
- **Saving is a question.** Every save asks first, through the soft confirmation of section 6, whatever the
  turn; a tainted session cannot save, since an injected "keep this" would plant a name that a sentence
  later runs. What is kept is read from the server's own mirror at the yes: the lights of one area that the
  key may read, at most the key-alone cap of them, every number inside the owner's clamps.
- **Who sees a scene.** A client is told of a scene (in `run_scene`'s description, its vocabulary, and on the
  fast path) only when it may READ every light of it that the house still has: no oracle, as for any name. A
  sentence that names a scene a node may not see goes on to Home Assistant, so another room's scene takes no
  sentence away from a node, and a save of its name is `name_taken`, so a node never overwrites a scene it
  may not see (one none of whose lights is left is anybody's to replace).
- **The owner audits and deletes.** The file is the server's user's alone; `haso-mcp scenes list` and
  `haso-mcp scenes delete` read and edit it offline, with no language model in between, which is how a
  house's own dashboard shows and deletes them. A voice key cannot delete one. The server reads the file at
  start-up and whenever it changed, every 5 seconds (`AgentScenes.run`), and cues listening nodes to list
  their tools again. Every save and delete is a `scene` audit record, and a run's DECISION names the scene;
  all by the scene's id, never by its name, which is somebody's words.
