# Architecture

This document explains how haso-mcp is put together, and why. It is written for a developer or a security
reviewer who meets the code for the first time. It covers the packages, the request path, the threat model
and the roadmap.

Three other documents fix the details:

- `docs/CONTRACTS.md` fixes what clients see.
- `docs/TELEMETRY.md` fixes what operators see.
- `docs/ENGINEERING.md` is the coding standard.

Examples use a fictional house, Elm Cottage (hallway, kitchen, lounge, study, bedroom).

## 1. Purpose

This section states the one assumption the whole design follows from. What the server is and is not:
`README.md`.

The assumption: a client can be wrong or hostile.

- **Wrong** means a prompt-injected model.
- **Hostile** means a stolen key, or a phone in the wrong hands.

The server bounds the harm either can do.

## 2. Two packages, and why

The server is split into a core and an adapter. This section says what each holds and why they are kept
apart.

```
src/haso_house/   the core: everything that knows about a house. Imports neither mcp nor starlette.
src/haso_mcp/     the adapter: MCP + HTTP on the outside, application services on the inside,
                  plus the composition root.
```

Why the split:

- **The SDK moves fast.** The MCP Python SDK 2.x removed sessions, renamed its server class and changed
  confirmation rounds. Everything that matters for safety lives in `haso_house`, tested without any
  protocol. So an SDK break costs a weekend in `haso_mcp`, not a rewrite.
- **The security review stays small.** `haso_mcp` translates and authenticates. It has no way to reach Home
  Assistant except through the application services.

A third package, `src/haso_demo/`, is not part of the server. It is the `haso-mcp-demo` command: Elm Cottage
behind the real server, with no Home Assistant. It sits on top of both packages and may use the test
doubles. Nothing in the server imports it (the import contract `nothing-imports-the-demo`, section 4).

## 3. Package map

This section lists every module with one line on what it holds. Use it to find where something lives and
where it is tested.

How to read it:

- `[tests/x]` is where a module's tests are.
- Modules without one are the shared contracts. They are tested in `tests/domain/`, `tests/ports/`,
  `tests/clock/` and `tests/testing/`.

Every package directory has a small public surface: its `__init__.py`.

- Everyone else imports a package's names from the package itself, never from a module inside it. An
  import-linter contract enforces it.
- So a package's inside can be reorganised without touching an importer.
- A meta-test holds `tests/` to the same rule for the shared packages `domain`, `ports` and `testing`.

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
    phones.py             a note to a phone: PhoneMessageRequest, MapsApp, TravelMode; the directions link the
                          server writes (https, one of two hosts, no start) and PhonePush, the ONLY shape a
                          note takes; `phone_push` refuses one too long to send          [tests/domain]
    services.py           HouseService: THE frozen table of (domain, service); ACTUATABLE_DOMAINS, SCOPE_DOMAINS;
                          SERVICE_DATA (a colour is three whole numbers, frozen once checked); ServiceCall;
                          CallStatus, EntityOutcome, ExecutionReport
    lengths.py            how long "for the next six hours" is, in whole minutes: `minutes_of`, and a length said back
                                                                                                 [tests/domain]
    phrases.py            `spoken_phrase`, THE rule for a name a person hears (the vocabulary, a scene's name),
                          and `spoken_name`, for a name inside a question the server asks
                                                                  [tests/usecases_reads_node, tests/policy_engine]
    routine_names.py      Routine, and RoutineNames: the ONE rule for which routine a sentence names
                                                                                                 [tests/domain]
    policy.py             NeverRule, the built-in NEVER list, NEVER_SERVICE_DOMAINS; PolicyDocument, clamps, the
                          routines, the colour opt-in, KEY_ALONE_SERVICES
    audited.py            AuditedTargets: the scripts and scenes the owner reviewed, and whether a scene still
                          sets only what was reviewed                      [tests/policy_engine, tests/ha_facades]
    withheld.py           what a client's own `routines` takes out of the house for it: `withheld_scripts`, and
                          `house_known_to`, which every lookup for a client looks in    [tests/policy_engine, tests/e2e]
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
    speech.py             say_in_room: SayInRoomRequest, `spoken_line` (ONE printable line, refused, never
                          cleaned), the limits StartSpeechScript in ha_messages.py is held to [tests/household]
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
    fake_house.py fake_ha_link.py          the in-memory house (its phones keep what they were sent);
                                           FakeHaLink over it, UncheckedHa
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
      speech.py           the frame of `script.turn_on` with its two variables; there is no reply to read
    transport.py          WsTransport protocol + websockets implementation        [tests/ha_link]
    link.py               auth (standalone | supervisor), correlation, reconnect; says once how
                          privileged its credential is                            [tests/ha_link]
    facades.py            VoiceHa: actuation + voice reads, own re-checks; OperatorHa: read-only diagnostics;
                          WitnessHa: state changes with origin; HouseholdHa: one calendar read; WeatherHa:
                          one forecast read, of the entity policy.yaml names; LocationHa: one read of the
                          configuration, of which the location is kept; TodoHa: read, add and complete on
                          the to-do lists household.yaml names; PhoneHa: one push, to a phone household.yaml
                          lists                                                 [tests/ha_facades]
    speech.py             SpeechHa: start the ONE speech script household.yaml names, for a room it lists
                                                                                  [tests/ha_facades]
    notify_actions.py     NotifyActionsHa: the names under `notify`, read for `lint` alone [tests/ha_facades]
  executor.py             ApprovedAction -> per-entity calls, 11 s backstop, shielded, audited [tests/executor]
  house_model.py          registry mirror, resync, no snapshot before first sync  [tests/house_model_resolver]
  resolver.py             TargetResolver: never truncates; a description means what the action acts on; a name
                          exactly, else by its English singular [tests/house_model_resolver]
  service_table.py        ActionKind x domain -> HouseService + data (pure); `plan_look`: a look for ONE light;
                          finite_number                                           [tests/policy_rules]
  policy/                 the gate; `from haso_house.policy import X`
    rules.py              tier by count, clamps, stated_by_user, the policy hash (pure) [tests/policy_rules]
    planning.py           what ONE target is sent, clamped, and what keeps it from the key alone: a number no
                          clamp bounds, a colour the owner did not open; a mute of a player that cannot
                          mute, as a volume (pure) [tests/policy_engine]
    wording.py            the confirmation prompt; a refusal worded by its cause  [tests/policy_engine]
    questions.py          the question of a client with a `confirm`: the action, the thing and the room, in
                          names it may read (pure)                                [tests/policy_engine]
    engine.py             tiers, decisions, the only minter; scope first, then size [tests/policy_engine]
    checks.py             the engine's pure checks of one target and one proof: `reach_of` (which scope
                          reaches it), `witness_rule`, `confirmation_owed`, `proof_is_enough` [tests/policy_engine]
    document.py reach.py  policy.yaml parser; key-alone reach generator           [tests/policy_document_reach]
    sections.py           what may stand under each key of policy.yaml, each judged by itself [tests/policy_document_reach]
    problems.py           how a policy.yaml that cannot load is told: a path and a fixed phrase, never
                          the file's words                                        [tests/policy_document_reach]
  fast_path/              from a sentence to a plan, executing nothing; `from haso_house.fast_path import X`
    intent_table.py       the built-in intents the fast path can plan, and their handlers' filters [tests/fast_path]
    planner.py            FastPathPlanner: recognise WITHOUT executing, narrow, settle where [tests/fast_path]
  challenges.py witness.py  ChallengeBook; WitnessWatcher, EntityEdgeWitness      [tests/challenges_witness]
  taint.py ratelimit.py   SessionTaint mirror; token buckets                      [tests/admission_limits]
  audit.py                JSONL audit log with rotation; the offline read of it; NoAuditLog; `forget_words`,
                          the one thing that changes a written line                        [tests/audit_log]
  audit_words.py          a line of the log without what a person said in it              [tests/audit_log]
  insights.py             audit records -> the owner's weekly report, as text and JSON (pure) [tests/audit_log]
  outbox.py               Outbox + JSONL store                                    [tests/outbox]
  scene_store.py          the agent scenes file, written whole under a lock; the commands' offline read and
                          delete                                                  [tests/agent_scenes]
  keys/                   who may call; `from haso_house.keys import X`           [tests/keys]
    document.py registry.py   the clients.yaml parser; YamlKeySource, KeyRegistry, the expiry report, keygen
    memory.py             KeyMemory: what an earlier clients.yaml took away stays away, over restarts
  usecases/               application services; `from haso_house.usecases import X`
    admission.py          the CallGuard: admit, charge and conclude               [tests/admission_limits]
    actuation.py control.py   the one actuation path (a dry run stops on it); act, run_routine, undo,
                          handle_utterance, which makes a sentence that names a routine that routine's
                          run_routine, and plans one that names a scene as its run [tests/usecases_actuation]
    call_records.py       what the trail keeps of one call on that path: its decision, its questions and
                          presses (pure)                                          [tests/usecases_actuation]
    named_plans.py        how the fast path reports a sentence that names a routine or scene whole, never
                          WHICH one                                               [tests/usecases_actuation]
    agent_scenes.py       AgentScenes, the scenes in force (read in the background, never by a request), who
                          may see one; run_scene, and a scene's run on the fast path [tests/agent_scenes, tests/e2e]
    scene_saving.py       save_scene: the question every save asks, and what a yes keeps [tests/usecases_actuation]
    answers.py            what the path ANSWERS (a run, a dry run, a refusal, THE "nothing there"), and
                          AnswerMemory: a call sent again is answered before it is decided [tests/usecases_actuation]
    undo.py               UndoMemory: each client's last action, five minutes; THE table of undoable kinds
                          and the prior state each is put back from  [tests/e2e, tests/usecases_actuation]
    muting.py             MutedVolumes: what `unmute` sets back on a player that cannot mute, the volume
                          before this server muted it; 64, in memory  [tests/usecases_actuation, tests/e2e]
    reads.py              find, query and the four context documents              [tests/usecases_reads_node]
    read_rows.py          the rows of `find` and `query`, pure: what each says of one entity, and when
                                                                                  [tests/usecases_reads_node]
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
    phones.py             PhoneService: `send_to_phone` over `PhoneHa`, which has no port of its own either
    speech.py             SpeechConfig (household.yaml's `speech`); SpeechService: `say_in_room` over
                          `SpeechHa`, a household write that keeps neither the room nor the words
    asking.py             AskFirst: the question before a write, for a client with `confirm: always`; and
                          what each question says
    config.py testing.py  the household.yaml model and the credentials file; a fake of each port
src/haso_mcp/
  envelope.py             ToolEnvelope <-> MCP structured content                 [tests/mcp_plumbing]
  schemas.py              every tool's published JSON input schema                [tests/mcp_plumbing]
  descriptions.py         what each tool says it is for: `run_routine` names the policy's routines,
                          `run_scene` the caller's scenes, a household tool what `reads_taint` makes a
                          read cost                                               [tests/mcp_plumbing]
  arguments.py            raw arguments -> domain requests, validated by US       [tests/mcp_plumbing]
  argument_fields.py      Fields: a call's arguments, read against its schema     [tests/mcp_plumbing]
  auth.py                 StaticKeyVerifier; MountDoor, what every mount does alike: the caller, tool visibility
                          and default-deny `open_call`, the `tool.call` span, crash and denial reports,
                          safe requests                                           [tests/mcp_plumbing]
  confirmation.py         confirmation rounds <-> InputRequiredResult; state codec [tests/mcp_plumbing]
  voice_server.py         the server for /voice/mcp                               [tests/mcp_servers]
  operator_server.py      the server for /operator/mcp, a SEPARATE object         [tests/mcp_servers]
  household_server.py     the server for /household/mcp, a THIRD object; serves only the tools whose source
                          household.yaml configures; a write may answer a confirmation round [tests/e2e]
  gate.py                 PreAuthGate: pure ASGI, ahead of all SDK parsing        [tests/http_gate]
  auth_journal.py         every 401 and 403 about a key: logged, audited, once    [tests/http_gate]
  routes.py               /healthz, /metrics; neither takes a key, so /metrics names no client and
                          counts no confirmation                                  [tests/routes_config]
  config/models.py loader.py   settings for standalone | supervisor               [tests/routes_config]
  asgi.py                 Starlette composition: gate, mounts, lifespan; BackgroundServices; uvicorn_config and
                          serve: one loopback worker                              [tests/app]
  app/container.py        the composition root, in three steps: `startup`, `core`, then each use case
                          its narrowest role and the three mounts                 [tests/app]
  app/startup.py          what the server loads before it starts (telemetry, policy, audit log, data
                          directory, link); every failure a `ConfigError` that names the file, never
                          quotes it                                               [tests/app]
  app/core.py             SecurityCore: the ONE place the approval seal, the NEVER list, the audited
                          targets, the house model, the engine, VoiceHa and the executor are built [tests/app]
  app/household.py        its household corner: household.yaml in, the wired mount out [tests/app]
  app/weather.py          its weather corner: built only when policy.yaml names an entity [tests/e2e]
  app/reads.py            its reads corner: `find`, `query` and the context documents, and `wire_spoken`, the
                          language and time zone of every spoken form             [tests/app]
  app/location.py         its location corner: built only when policy.yaml has a `location` key [tests/e2e]
  app/vocabulary.py       its vocabulary corner: the policy's routines and scenes, the audit trail [tests/app]
  app/scenes.py           its agent scenes corner: built only when policy.yaml says `agent_scenes` [tests/e2e]
  app/cli.py              serve, init, keygen, policy-explain, reach, lint, insights, keys, scenes,
                          forget-words                                                    [tests/cli]
  app/mirroring.py        one full picture of the house for a command that reads it and ends, and what is
                          said when Home Assistant refuses the token or does not answer [tests/cli]
  app/lint.py             what `lint` checks: HouseLint over one snapshot, LintReport; a finding never
                          quotes a key, a hash or a token                         [tests/cli]
  app/lint_reach.py       what it warns of although every name resolves: what opens or protects less
                          than it seems to                                        [tests/cli]
  app/scene_commands.py   `scenes list` and `scenes delete`, offline, as the server's user [tests/cli]
  app/words.py            `audit_text_days`: old words leave the audit log once a day        [tests/app]
  app/word_commands.py    `forget-words`: one client's words leave it at once                [tests/cli]
  app/key_commands.py     `keys`: which clients.yaml is in force; a key taken out by mistake [tests/cli]
  app/house_survey.py     what `init` makes of a house (pure): the room, the lights that may be something else,
                          what looks safe and why; `shown`, the one way a name leaves [tests/cli]
  app/draft_files.py      the three drafts as text (pure): every value quoted, every name in a comment [tests/cli]
  app/init_command.py     `init`: reads the house, writes the drafts beside DIR, has the server load, lint and
                          list the reach of them, and only then gives them their name [tests/cli]
src/haso_demo/            `haso-mcp-demo`: Elm Cottage behind the real server; nothing in the server
                          imports it, and it may use the test doubles             [tests/demo]
  cli.py                  the command: `tour` (the rules in a few seconds), `serve` (on 127.0.0.1)
  cottage.py              the real server wired to FakeHouse, with Elm Cottage's own keys
  client.py               a small MCP client, in process: the wire format of a real voice node
  tour.py                 the scripted tour, on virtual time; it presses its own confirm button
tests/fixtures/           elm_clients.yaml, elm_policy.yaml: the documented example files, frozen
tests/integration_core/   the real engine, resolver, facades, executor, ledger together
tests/e2e/                the real ASGI app, real keys, Elm Cottage
tests/demo/               the demo's tour and serve, run as a user would
tests/release_docs/       the examples, the deployment files and the guides' file names
tests/meta/               repository rules: secrets, local paths, file size, the layering no import contract can
                          express, docs/TELEMETRY.md equal to the catalogue, AGENTS.md true to the tree
```

## 4. Layers

This section shows which code may import which. Imports point inwards. `import-linter` enforces this from
`pyproject.toml`. Modules on one line are siblings and may not import each other.

```
   haso_demo                        the demo: on top of everything, imported by nothing
        |
   haso_mcp.app                     the only place that knows every concrete class
        |
   haso_mcp.asgi
        |
   voice_server | operator_server | household_server | routes
        |
   confirmation | auth | gate | auth_journal
        |
   envelope | schemas | descriptions | arguments | config
        |
   argument_fields                                                          haso_mcp
  ------+---------------------------------------------------------------------------
   haso_house.usecases | household  usecases: PORTS only; household: also haso_house.ha         haso_house
        |
   ha | policy | fast_path | telemetry | house_model | resolver | executor |
   challenges | witness | taint | outbox | ratelimit | audit | insights | keys | scene_store
        |
   service_table
        |
   testing                 nothing in production may import it
        |
   clock
        |
   ports
        |
   domain
```

The `layers` contract alone would be decorative. Further contracts in `pyproject.toml` make it useful:

- **Use cases see ports only** (`usecases-see-ports-only`).
  - `haso_house.usecases` may not import `haso_house.ha`, `policy`, `executor` or any other concrete core
    module.
  - The composition root hands each use case the role it needs.
  - So a voice use case cannot reach `OperatorHa` or `WitnessHa`: it cannot import `haso_house.ha` at all.
  - `haso_house.household` may import `haso_house.ha`, for the narrow facade of each of its sources
    (`HouseholdHa`, `TodoHa`, `PhoneHa`, `SpeechHa`).
- **The adapter sees ports only** (`adapter-sees-ports-only`). Outside `haso_mcp.app`, `haso_mcp` imports
  `haso_house.domain` and `haso_house.ports` and nothing else.
- **Packages are imported whole** (`packages-are-imported-whole`).
  - Everyone outside a package imports names from the package (`from haso_house.domain import EntityId`),
    never from a module inside it.
  - This covers `haso_house.domain`, `ports`, `testing`, `ha`, `policy`, `fast_path`, `telemetry`,
    `usecases`, `household`, `keys`, and `haso_mcp.config`.
  - A meta-test says the same for `tests/` and the three shared packages `domain`, `ports` and `testing`.
    A package's own unit tests may reach its inner modules.
  - Inside a package, modules import each other by full path, never through the package root.
- **Vendor libraries stay in their adapter** (`vendor-libraries-stay-in-their-adapter`).
  - `websockets` only in `haso_house.ha`.
  - structlog, OpenTelemetry and Prometheus only in `haso_house.telemetry`.
- **The core is transport-agnostic** (`core-is-transport-agnostic`): `haso_house` imports neither the MCP SDK
  nor a web framework. `haso_mcp` imports both, and the demo uses starlette's types.
- **Test doubles stay out of production** (`test-doubles-stay-out-of-production`): nothing in `haso_house`
  or `haso_mcp` imports `haso_house.testing` or the household fakes. Only the tests and the demo do.
- **Nothing imports the demo** (`nothing-imports-the-demo`): `haso_house` and `haso_mcp` never import
  `haso_demo`.

Some rules cannot be written as import contracts. They are AST meta-tests in
`tests/meta/test_architecture_rules.py`:

- Home Assistant command strings live only in `haso_house.ha.commands`.
- `.call_service(` is called only from `haso_house.executor` and `haso_house.ha`.
- The `CallService` request is built only in `haso_house.ha`.
- A minter is reachable only from the policy engine and the composition root's security core
  (`haso_mcp.app.core`). `.mint(` is reserved for it, which is why the challenge ledger's method is
  `issue`.
- Witnessed `Evidence` is constructed only in `haso_house.witness`.
- No production code imports a test double.

Ports are structural (`typing.Protocol`), so an implementation does not import its port. Instead, a test in
the implementing package assigns the object to a variable of the port's type, and pyright checks the fit.

## 5. The request path of `act`, from HTTP to Home Assistant and back

This section follows one call through every stage, in order. A kitchen node calls
`act(action="turn_on", targets={"area": "lounge", "domain": "light"})`.

1. **Gate.** `PreAuthGate` is pure ASGI and runs ahead of every byte of SDK parsing. It:
   - applies the body-size cap;
   - refuses any request carrying `CF-Connecting-IP`, `Cf-Ray` or `X-Forwarded-For`, because the server
     is never meant to sit behind a proxy: the way in for a person's devices ends at Home Assistant
     (section 11);
   - pins `Host`;
   - takes only a POST on a mount;
   - checks the bearer key once, with `ClientDirectory.authenticate`.

   It checks the key for two purposes only:
   - **Back-off.** Its back-off turns away requests WITHOUT a valid key. Every client of a one-machine
     deployment shares `127.0.0.1`. A back-off that also hit valid keys would let one revoked node lock
     the house out.
   - **One journal.** It is the single place that classifies, logs and audits every 401 and 403 about a key
     (`auth_journal`). What the gate itself refused, a proxied request's 403 included, is a log event and a
     counter (`http.gate.refused`), and no audit record.
2. **Auth.** The SDK's bearer backend calls `StaticKeyVerifier`, which calls the same
   `ClientDirectory.authenticate`.
   - The key is hashed and compared in constant time with every stored hash.
   - No valid key means 401.
   - A key of the wrong kind for this mount, or of a suspended client, gets a token without the mount's
     scope. The SDK answers that with 403.
   - The principal is the client id.
3. **Visibility.** Every server is built on the SDK's low-level `Server`, whose `tools/list` and
   `tools/call` handlers are ours.
   - A tool the key's scopes do not open is left out of the list.
   - A call to such a tool is answered "unknown tool" (logged as `tool.call.denied`). So its existence is
     not revealed.
   - The published input schemas are the ones in `docs/CONTRACTS.md`, word for word. The SDK does not
     validate against them.
4. **Turn claims and arguments.** A turn claim is the node's description of the current turn: whether a
   wake word was heard, and whether the session is tainted, that is, has consumed untrusted content
   (`docs/CONTRACTS.md` section 2). The handler:
   - binds the telemetry context;
   - builds a `CallContext` whose `client` comes from the key;
   - reads `_meta["io.github.voice-node/turn"]` with `TurnClaims.from_meta`. A missing or malformed claim
     becomes "tainted, no wake word".

   `haso_mcp.arguments` then turns the raw arguments into an `ActRequest`. A value that breaks an
   invariant is answered `refused / invalid_arguments`:
   - as an ordinary result, without repeating the value;
   - after being admitted, so it costs a rate-limit token;
   - and concluded, so it is audited, like any other call.
5. **Admit.** `ControlUseCase.act` starts with `CallGuard.admit`. It checks suspension, client kind and
   scope (again: this is the check that counts), and the rate bucket. A refusal is concluded and nothing
   else happens.
   - **Taint.** `TaintLedger.observe` folds the claim into the server's own view of the session. A claim
     can only raise it.
   - **Dry run.** A dry run asks with `peek` instead, which reads that view and leaves it as it was. A
     replay of recorded sessions must not push the live ones out of the bounded mirror.

   THEN, for a first round that is no dry run, `AnswerMemory.given` (`usecases/answers.py`) runs:
   - The very same call, while it is still under way, is waited for and answered with what it came to,
     however long its run takes. A confirmed call is under way from the moment its yes is used up.
   - A call carried out in the last 60 seconds, with the same client, idempotency key and argument
     digest, is answered with its first answer, marked `replayed`.
   - Steps 6 to 9 then do not happen: nothing is resolved, put to policy, asked or run. The trail gets the
     `tool_call` record only.
   - The same key with another digest is `idempotency_conflict`.
   - The memory is filled in step 9, from the run's own final answer, only when something executed.
   - It is bounded (256 answers, least recently asked first) and in memory only.

   It sits HERE, behind admission and in front of policy, for two reasons. Policy would otherwise ask for
   a confirmation of something that is done. And the fast path would recognise a sentence on the state its
   own run left.
6. **Resolve.** One `HouseView.snapshot()` is taken. Without one, the answer is
   `unavailable / house_not_synced`. `TargetLookup.resolve` turns the selector into EVERY matching entity.
   It never truncates.
   - An absent area means the caller's own room. That comes from its key, never from an argument.
   - `"*"` means the whole house.
   - A selector that only DESCRIBES (a name, an area) means what the action can act on (`domains_of` of
     the service table). A room's sensors, `update` and `button` entities and a lamp's `switch` twin are
     not targets. They count toward no cap.
   - This only narrows. Written-out ids and a written-out domain are handed on as written. So is a
     description that matched nothing the action acts on. Policy refuses those.
7. **Policy tier.** The use case builds two values and calls `PolicyDecider.evaluate`:
   - a `ProposedAction`: what policy may look at;
   - an `ActuationRef` (request id, idempotency key, argument digest): what an approval carries, and no
     decision reads.

   On resolved ids, the engine applies these rules in order:
   1. the client's scopes, and its own list of routines (`Client.may_run`): a routine outside it is out of
      scope, as an entity is, and is answered as a routine nobody declared;
   2. the size limit: more than `limits.witness_max_entities` of policy.yaml (12 by default) is refused;
   3. the NEVER list;
   4. the clamps: a number is brought inside the owner's bounds BEFORE a service is planned with it;
   5. the frozen service table;
   6. the audited scenes and scripts, and whether a scene still sets only what was reviewed. Then a routine's
      length of time, if one was asked for: outside its limits is a refusal here, so nobody is asked about it;
   7. the blast-radius tier: more than `limits.key_alone_max_entities` (6 by default) is WITNESS. A
      client's own `key_alone.max_entities` can lower that number for it, never raise it;
   8. labels and services that always need a witness;
   9. a missing clamp (WITNESS);
   10. a colour policy.yaml did not open to the key alone (WITNESS);
   11. the taint rule;
   12. the soft-confirmation triggers: policy.yaml's, a routine's own question, and the client's `confirm`.

   **Why scope comes first, then size.** A refusal must never depend on something the caller could not
   already see. Counted first, a group of twelve lights beside one more id would tell whether that id
   exists.

   **What is counted** is what Home Assistant would act on. A group light is its members, each once. So a
   group named beside its own bulbs adds nothing. Scope, NEVER, labels and clamps are still judged on
   every member. A label or a NEVER pin on the group ITSELF is judged too (`group_verdict` in
   `policy/rules.py`), for every request that goes through the group: it can only raise the tier. So is
   what stands on the members of a switch GROUP that a light shows (`verdict_behind`). The lowest layer is
   told only what is called, so it can check neither a second time.

   **Lights.** A `set_light` is planned light by light (`policy/planning.py`). Each light is sent only
   what its `supported_color_modes` can take. The missing-clamp and colour rules (9 and 10) judge what it
   is SENT. So a colour a white light cannot show asks for nothing, and is named back as left out.

   **Players that cannot mute.** A media player that takes a volume and does not say `VOLUME_MUTE`
   (`mutes_by_volume` in `domain/entities.py`) is muted with a volume of 0, and unmuted with the volume
   it had before. That volume is server state, kept by `MutedVolumes` (`usecases/muting.py`). The
   proposal carries it to the engine (`ProposedAction.volumes_before_mute`), as it carries the taint
   ledger's answer, so the engine stays pure and `policy_explain` sees what `evaluate` sees. From there
   on both are judged as `set_volume` is, its clamp and the missing-clamp rule included. An `unmute`
   sends a player with no volume remembered nothing (`volume_unknown`), and the other targets go ahead,
   as a light that cannot show a colour is sent the rest. Only an `unmute` left with nothing to send is
   refused.

   **The two caps** are the owner's blast-radius choice and nothing else.
   - They change how many entities ONE request may touch, never which entities a key reaches.
   - They are `EntityLimits` in `domain/policy.py`. The code bounds them at 32 and 64.
   - `ApprovedAction` refuses a larger set, whatever a policy says.

   **When a person's yes is enough.** ONE cause of the WITNESS tier can be answered by a person's yes. All
   of these must hold:
   - the COUNT alone raised the tier (every target by itself is key-alone);
   - the client has NO witness set up;
   - the owner's `limits.many_without_witness` says `ask` (the default);
   - the request touches at most 32 entities, the most a key-alone approval can hold, whatever
     `witness_max_entities` says.

   The call is then a KEY_ALONE action that owes a SOFT confirmation saying how many. It goes through the
   soft-confirmation machinery as it is. So the rule "a client's own yes never opens the WITNESS tier"
   stands. A label, a witness-tier service, the witness scope, a missing clamp, and any client that HAS a
   witness are untouched by it. The code: `raised_by_count_alone` and `asked_not_refused` in
   `policy/rules.py`; the sentences in `policy/wording.py`.

   **Audit first.** The decision is audited BEFORE anything runs. If the audit trail cannot be written,
   the answer is `unavailable / audit_unavailable` and nothing runs.
8. **Execute, or confirm first.** A call with `dry_run: true` stops HERE, whatever was decided. It answers
   what would have happened (`docs/CONTRACTS.md` section 3). It opens, runs, caches and remembers nothing.
   Otherwise the decision chooses the branch:
   - **`Approved`.** The state of each target is read from the snapshot, for `undo` (`usecases/undo.py`).
     Then step 9, after which `MutedVolumes` keeps or forgets the volume of each player that cannot
     mute and was sent a volume, and hands what a `mute` kept to the undo memory. `undo` itself is no
     second path: it proposes the inverse of the caller's last executed action as an ordinary
     `EntityAction`, and enters at step 5 like `act`. Its `unmute` carries the volumes it read itself.
   - **`NeedsConfirmation`.** After `RateLimiter.try_mint`, `ChallengeLedger.issue` opens a single-use
     challenge. It is bound to client, tool, argument digest, the ids of the targets that would be sent
     something (a player an `unmute` sends nothing is not one), policy hash and an absolute deadline. The
     adapter answers with a confirmation round (section 6). Nothing has run. A challenge that is confirmed
     gives its mint back (`RateLimiter.refund_mint`): the cap counts the questions nobody said yes to.
   - **`Refused`.** A `refused` envelope, with one exception: `out_of_scope` is answered `miss / no_match`,
     byte for byte what a target that does not exist gets. Only a NEVER refusal names targets, and only the
     ones the caller had named itself.
9. **Executor.** `ActionRunner.execute`:
   - refuses an action its `ApprovalSeal` does not cover;
   - answers a repeated (client, idempotency key, digest) from its cache. This is the LAST guard against
     a second run. It also joins a run still in flight, and covers whatever the answer memory of step 5
     has lost;
   - refuses a reused key with other arguments;
   - otherwise calls `ServiceCaller.call_service` once per entity, at most four at a time.

   **Order on one entity.** A call takes its turn on its entity when its run STARTS. So a later run's call
   on the same entity lands after the earlier one, even while that one still waits for room. "All the
   lights on ... no, not the study" leaves the study light off. Only then does a run wait for another.

   **Time limits.**
   - The caller's own limit (`VoiceHa`, 10 s) reports a dead call. It is ONE bound, long enough for a
     slow hub whose late answer is still a success.
   - A target whose state is `unavailable` is a failed call (`entity_unavailable`), and nothing is sent
     for it.
   - The executor's 11 s `wait_at_most` is a backstop above it. So the worst run of 12 entities (the
     default cap) takes 35 s, its audit write included.

   **Ownership.** The run is a task the executor OWNS: its `aclose` drains it at shutdown. It is shielded
   from the client's cancellation. It writes the EXECUTION audit record itself, so the record exists even
   when the client has hung up. It then tells the use case what the run came to (`when_ended`), so that the
   answer and what `undo` puts back are kept as if the client had waited.
10. **VoiceHa, the frozen service table.** `VoiceHa.call_service` looks every target up in the current
    snapshot. It re-checks, on its own, the NEVER list and (for a script or a scene) the owner's audited
    list. Only then does it build the one actuating request, `CallService`:
    - its `service` can only be a member of `HouseService`;
    - its targets can only be explicit entity ids of that service's domain;
    - its data can only hold the keys `SERVICE_DATA` lists for that service.
11. **The link.** `haso_house.ha.link` asks `haso_house.ha.commands` for the frames. It sends them over the
    one WebSocket, correlates the reply and returns it, within the time limit its caller gave.
12. **Audit.** The `ExecutionReport` becomes an envelope: `ok`, `partial / some_calls_failed` or
    `unavailable / execution_failed`. `CallGuard.conclude` writes the TOOL_CALL record.
13. **Telemetry.** Spans nest as `http.request` > `tools/call act` > `tool.call` > `resolver.resolve`,
    `policy.evaluate`, `executor.execute` > `executor.call` > `ha.request`. Counters and histograms are in
    `docs/TELEMETRY.md`. The adapter wraps the envelope as MCP structured content. A refusal is a normal
    result, not an MCP error: the client must be able to read `status` and speak `say`.

## 6. Confirmation: a soft round, or a witness challenge

This section explains the two ways a person confirms an action, and why only the server's own ledger can
accept one. The rules round by round are in `docs/CONTRACTS.md` section 5.

Both ride on the protocol's multi-round result:

1. The first call is answered "input required", with a sealed state.
2. The client retries the same call.

**The challenge ledger is the only authority.** The SDK seals the state to the principal, the tool and the
argument digest, for 70 seconds here (not its default ten minutes). But it does not enforce single use or
our deadline. So an id the ledger does not hold is refused, whatever the seal says.

A state the seal rejects never reaches a use case. The adapter stands its own middleware around the SDK's
boundary. So every rejection is logged and counted (`confirmation.state.rejected`), including the ones the
SDK makes after unsealing.

The two kinds of confirmation:

- **Soft** (KEY_ALONE tier).
  - It is asked:
    - when the turn had no wake word, or the client says that media is playing (`soft_confirm` can turn each
      off);
    - before every run of a routine with its own question, `ask` in policy.yaml, in the owner's words;
    - before whatever the `confirm` of a client's entry covers, in words that name what a yes would do;
    - for a count above the key-alone cap, when no witness is set up (section 5, step 7);
    - before every save of an agent scene (section 14).
  - The round carries a yes/no form. The client asks the person (a spoken code word, a knob press) and
    retries with the answer.
  - This defeats a television talking to the node. It does not defeat a compromised node.
  - That is why it is only ever accepted for the KEY_ALONE tier. `ApprovedAction` itself refuses a WITNESS
    action whose proof is a client's yes.
- **Witness** (everything wider).
  - The round carries state only. The client speaks the server-authored prompt once and retries.
  - Each retry long-polls about ten seconds for evidence.
  - Evidence is something the SERVER observes through Home Assistant. Nothing the client sends is
    evidence.

Witness evidence is an off-to-on edge that is all of these:

- on the `binary_sensor` pinned to that client by domain, platform and unique id;
- from a real `off`;
- of LOCAL origin;
- confirmed against the entity's live state;
- observed after the mint and before the deadline;
- serving one challenge only;
- debounced: `off` for two seconds beforehand (`MIN_SETTLE_S`).

A press before the request proves nothing. A press that ONLY the debounce rejects is no evidence either:
the witness hands the ledger a `DebouncedPress`, never an `Evidence`. The challenge stays as it was and its
held round ends. That one round says "Press once more.", once in the life of the challenge.

**One open challenge per client.** A client's newest request normally replaces its open challenge. A live
WITNESS challenge is the exception: only a request of the SAME session replaces it. A person may be walking to
the button for THAT question. Any other request of that client THAT NEEDS A CONFIRMATION, from another session
or with no usable claim, is refused `challenge_mint_limited` until the button is pressed or the challenge
expires. Requests that need none still run. So a second holder of the same key cannot swap its own request in
for the press.

**Nobody but the witness module can make evidence, and nobody but the ledger can hand it on.**

- A meta-test allows `Evidence(...)` to be constructed only in `haso_house.witness`.
- The witness watcher holds an `EvidenceInbox`: it can offer, nothing else.
- A use case never passes a proof IN. `ChallengeLedger.consume` hands back a `ConfirmedChallenge`. Its
  proof is the evidence the ledger itself accepted (or, for a soft round, a confirmation the ledger
  stamps).
- The policy engine still checks that the evidence is this client's, on this client's pin, and LOCAL.
- `ApprovedAction` checks client, origin and age once more.

**A pin cannot confirm itself.**

- It is always a `binary_sensor`, which no service of the frozen table targets.
- A platform that software or the clock drives is refused (the list is in CONTRACTS section 7).
- Two clients cannot share one.

**The retry.** A retry is free of the rate limit only while it IS the retry of a pending challenge. When
the ledger refuses the id, `CallGuard.charge` takes the token after all. After the long-poll, the use case:

1. looks up the client again, and the key that asked, before consuming. So a key revoked while its owner
   walked to the button confirms nothing, also where the client has a second key that is still good;
2. consumes the challenge (single use);
3. takes a NEW snapshot, resolves, and evaluates again with the proof;
4. refuses with `policy_changed` if the entity ids or the policy hash differ from what the challenge was
   bound to.

So a label added or an entity moved in the meantime cancels the action.

## 7. One HaLink, ten facades, and why enforcement sits at the bottom

This section explains why the last line of defence is structural, and what each facade may do. A facade is
a narrow view of the one Home Assistant connection, built for one kind of caller.

In `supervisor` mode the server's credential is admin-equivalent. A single wrong service string could reach
`hassio.host_shutdown`. A policy engine that is right almost always is not good enough for that. So the last
line of defence is structural, and it sits in the lowest layer:

```
                     HaLink   one connection, one credential, a CLOSED set of typed requests
                        |
        +---------------+----------------+
     VoiceHa        OperatorHa       WitnessHa          HouseholdHa, WeatherHa, LocationHa, TodoHa,
  ServiceCaller   DiagnosticsReader  WitnessFeed        PhoneHa, SpeechHa: one request each:
                                     (StateFeed)        GetCalendarEvents, GetWeatherForecast,
                                                        FetchLocation, NotifyPhone,
                                                        StartSpeechScript; TodoHa three:
                                                        GetTodoItems, AddTodoItem,
                                                        CompleteTodoItem;
                                                        NotifyActionsHa, for `lint`:
                                                        FetchNotifyActions
  SentenceRecogniser
  RecorderReader
```

**The link and the one actuating request.**

- The link accepts only the request types in `domain/ha_messages.py`. There is no "send this raw command".
- Exactly one request actuates through the frozen table: `CallService`. Its type makes most of the NEVER list
  unrepresentable. No lock, alarm, `homeassistant.*`, `hassio.*`, `shell_command.*`, update, automation or
  pairing service is a member of `HouseService`. A test keeps that table disjoint from
  `NEVER_SERVICE_DOMAINS`.
- A call cannot be widened after policy checked it. Home Assistant merges a call's target with its data.
  So `ServiceCall` accepts only the data keys `SERVICE_DATA` lists for its service, each inside its range.
  It never accepts `entity_id`, `area_id`, `device_id`, `label_id` or `floor_id`, and the codec refuses
  those again. The same constant feeds the service table and the in-memory house, so they cannot drift
  apart.

**VoiceHa re-checks on its own.**

- Only `VoiceHa` may build `CallService`.
- It re-checks against the SAME objects the engine uses: the NEVER list (`NeverRules`), and for scripts and
  scenes the owner's audited list (`AuditedTargets`). A script can do anything the NEVER list forbids.
  `SecurityCore` (`src/haso_mcp/app/core.py`) builds those objects once and hands them to both.
- If either check ever fires, the engine and the facade disagree. It is logged at `error` as
  `ha.voice.blocked`, counted under `layer="facade"`, and should page someone.
- `ApprovedAction` adds that, on this path, a script is only ever turned on by `run_routine`. (`SpeechHa`
  below starts the one speech script household.yaml names, on a narrow path of its own.)
- The NEVER list fails closed where Home Assistant's data can be missing: a cover with NO device class is
  treated as an entry cover.

**Each consumer gets the narrowest role.** The executor can call services but not read a system log. The
witness watcher sees events but cannot call a service. Operator code has no actuation path at all.

**The read-only facades.**

- **`HouseholdHa`** (the household mount) can build ONE request, `GetCalendarEvents`.
  - It is a response-only read of one explicit calendar. It is not `CallService` and is not in the frozen
    table.
  - Its decoder keeps start, end and a cut title. A description or a location has no field to travel in.
- **`WeatherHa`** can build ONE request too, `GetWeatherForecast`: the response-only read
  `weather.get_forecasts`.
  - Home Assistant takes it as a service call. So this is where a wider door could open, and it has none.
  - The facade's only argument is the KIND of forecast (hourly, daily).
  - The entity is the one policy.yaml names, found by its reference on the mirror.
  - The request type refuses an entity id of another domain.
  - Domain and service are written in the codec and nowhere else.
  - It is not `CallService`, is not in the frozen table (nineteen pairs, as before) and never passes the
    executor.
  - What the provider sent is reduced, where it is decoded, to the typed fields of `domain/weather.py`: a
    condition of a fixed vocabulary, numbers inside their ranges, a time the server wrote.
  - There is no text field, so a forecast cannot carry a sentence to a client's language model. The read
    does not taint.
- **`NotifyActionsHa`** (`ha/notify_actions.py`) can build ONE request, `FetchNotifyActions`: the list of Home
  Assistant's actions, read with `get_services`, of which the decoder keeps the names under `notify`. It calls
  none of them. Only `haso-mcp lint` builds it, when household.yaml lists phones; `serve` never asks.
- **`LocationHa`** can build ONE request, `FetchLocation`: Home Assistant's own core configuration, read
  with the WebSocket command `get_config`.
  - It takes nothing from anybody, not even a kind. It is not a service call.
  - The configuration also holds the house's directories, URLs and loaded components. The decoder keeps
    the location alone and drops the rest where the reply is read. That is `HouseLocation` in
    `domain/location.py`: two numbers, a country code, a zone's name, and the home's name as one cut line.
  - The coordinates are rounded to the decimals policy.yaml allows on their way out of the use case,
    never before. So nothing upstream depends on an owner's choice.
  - It is the owner's data, so the read does not taint.
  - Without policy.yaml's `location` key, the facade is never built.

**`TodoHa` and `PhoneHa`, the other facades that WRITE.** Besides `VoiceHa`, only they and `SpeechHa`
below change anything: `TodoHa` writes to-do lists, `PhoneHa` a note to a phone.

- It can build three requests (`GetTodoItems`, `AddTodoItem`, `CompleteTodoItem`). Each refuses an entity
  id of another domain than `todo`.
- A caller says three things: WHICH of the lists household.yaml names, the item text, and (to complete an
  item) an item the facade itself read. Any other list reference is refused before the mirror is asked.
- The entity is found by reference on the mirror. Domain, service and the one writable status,
  `completed`, are literals of the codec.
- None of it is `CallService`, is in the frozen table (nineteen pairs, as before) or passes the executor or
  the policy engine. A shopping list is not the house. The household mount keeps its own narrow path, as the
  calendar read does.
- No tier asks about it. A client whose own `confirm` is `always` is asked before each household write, by
  `HouseholdDesk.write` and `AskFirst`, through the one book of challenges.
- An item's summary is somebody else's text. The decoder keeps one printable line and the uid, which never
  leaves the server. The read taints (unless household.yaml says `reads_taint: false`), and the two writes
  are refused once tainted.

`PhoneHa` builds ONE request, `NotifyPhone`: the legacy action `notify.<name>` of the Companion app.

- The facade takes an action only if household.yaml's `phones` lists it, and the request type takes only
  a Companion app phone's own action, `mobile_app_` and then `a-z`, `0-9` and `_`: never `notify`
  itself, which reaches every phone, nor another notifier. The codec writes the domain `notify` and sends
  no target. So the action is the one place configuration names a service, and only within `notify`.
- What it sends is a `PhonePush` (`domain/phones.py`), and its `data` is derived, never passed in: a
  group, and with directions a tag and the link, as `url` for iOS and as `clickAction` for Android. The
  link is one the server wrote, https, to Apple Maps or Google Maps, at most 2,048 characters. A model's
  words reach the phone as the message and the title alone. A message whose first word the Android app
  would take as a command is refused, and so is a message or title that opens a template (`{{`, `{%`,
  `{#`), which a Home Assistant before 2024.10 would render with the run of the house.
- It is not `notify.send_message` (no entity; the push goes to the phone's app), not `CallService`, not in
  the frozen table, and it passes neither the executor nor the policy engine. A note is not the house.
- The service refuses it once tainted, as it does the to-do writes, and audits it without its words.

**`SpeechHa`, which starts the owner's ONE speech script** (`ha/speech.py`). A script can do anything, so
this is where a wide door could open, and it has none.

- It can build ONE request, `StartSpeechScript`: `script.turn_on` with the variables `room` and `message`,
  started without waiting. The request type refuses any entity id but a script's, and a room or message
  that is not one short printable line.
- The script is the one household.yaml names, fixed when the facade is built and found by its reference
  on the mirror; no parameter can name another. A room must be one household.yaml lists, as it spells it.
  Domain and service are literals of the codec.
- It is not `CallService`, is not in the frozen table (nineteen pairs, as before) and never passes the
  executor, the policy engine or a confirmation. What the script does is the owner's choice: a key with
  `household:write` can have it say anything in the rooms listed, in an untainted session only.

**`policy_explain` cannot act.** It is built from a `PolicyExplainer`, a port that cannot produce an
`ApprovedAction`, and it holds no executor.

**Approvals close the loop from the other side.**

- Only an `ApprovalMinter` can create an `ApprovedAction`.
- A seal hands out exactly one minter. `SecurityCore` gives it to the policy engine, and the executor holds
  the seal alone.
- A tool handler that tried to build its own approval would raise `ForgedApprovalError`.

`SecurityCore` (`src/haso_mcp/app/core.py`) is the one place the approval seal, the NEVER list, the
audited targets, the house model, the engine, `VoiceHa` and the executor are built.

The registry mirror (`house_model`) is the one other holder of the link. It loads registries and states and
listens for changes. A meta-test stops it, and everything else outside `haso_house.ha`, from naming
`CallService`.

## 8. The fast path

This section explains how a node acts on a plain sentence without a language model. `handle_utterance` does
it. It is for the client's own code. The server LISTS it like any other tool and cannot tell who wrote the
sentence. So the CLIENT must leave it, `node_hello` and `outbox_ack` out of what it declares to its model, and
pass it only what speech to text heard.

1. **Gate, auth, visibility and turn claims**, exactly as `act`.
2. **A routine or a scene named WHOLE is not recognised at all.**
   - A sentence names a routine of policy.yaml when it is the routine's id said as words, or one of its
     `phrases`. They are compared by `routine_key`: case, punctuation other than `'`, and spaces aside
     (`RoutineNames.named` in `domain/routine_names.py`). A sentence that names nothing as it was said is
     compared once more without "please", "can you" and the like at its ends.
   - A routine that takes a length of time is also named by a sentence that holds one, "for six hours". The
     length is read from the words as said (`minutes_of` in `domain/lengths.py`), never from the
     `routine_key`, which drops the point of "1.5". What cannot be read for certain names nothing.
   - For a client whose key opens `run_routine`, the call becomes that routine's `run_routine`, from
     `CallGuard.admit` to the audit trail. It runs under the sentence's idempotency key and digest.
   - So a script is still turned on by `run_routine` alone, as `ApprovedAction` insists. A witness routine
     still waits for the button. A tainted session is refused one, even after a wake word.
   - A sentence that names an agent scene WHOLE, one the caller may see (section 14), is not recognised
     either. It is PLANNED as that scene's run and goes on at step 5, still as this tool's call.
   - Every other sentence goes on below, admitted exactly as `act`.
3. **Recognition comes FIRST.** In `UtterancePlanner.plan`, the recogniser asks Home Assistant what the
   sentence WOULD do, without executing it.
   - The reply's targets are CANDIDATES: the matcher filters by name, area and domain only.
   - Home Assistant matches a sentence that names no area ("turn on the lights") only when it is told which
     device heard it. So the planner passes the device of the client's `anchor` entity, as long as that entity
     stands in the client's own `area` in Home Assistant. Without an anchor, or with one that was moved to
     another room, the client misses such sentences, silently, and its language model calls `act` instead.
   - Home Assistant knows a name only as it is written. So an English sentence it did NOT recognise (not a
     trigger either) is asked ONCE more with its words made singular (`singular_sentence`). "turn off the
     lounge lamps" becomes "turn off the lounge lamp", unless a name the singular would lose is said
     ("Garden Lights").
   - The second answer is planned from only when it was recognised and its plan passes `_retry_kept`:
     with no place said, every target is in the caller's own room (never one clear place elsewhere), and no
     target is reached by a one-word name another entity of its room also holds (`may_mean_more`).
   - A recognised sentence is never asked again. `fast_path.planned` says so in `retry`.
4. **Narrowing.** The intent table carries, per intent, the filters the stock handler applies (required
   domains, supported features, states). Candidates are narrowed against the snapshot.
   - `HassLightSet` with a `color` or a `temperature` slot is planned as `set_light` (`row_for`). Its look
     policy then sends each light only what it can take. With a brightness alone it stays
     `set_brightness`.
   - Sentence triggers, timers and intents with no house target are `not_actionable`.
   - Nothing recognised is `not_recognised`.
   - A sentence that names a kind of thing, and no name, area or floor ("turn off all the lights"), means the
     whole house: every candidate is kept, in whatever room.
   - These are `no_match`: nothing left after filtering; a target of a domain the table does not plan; for a
     sentence that means the whole house, one thing Home Assistant names and the snapshot does not have; for
     any other, targets that are neither in the caller's room nor in one single other area. A plan is the
     whole of what the sentence meant, or there is no plan.
   - Those are the PLANNER's outcomes (`fast_path.planned`, `policy_explain`). On the wire every miss is
     the same silent `miss / not_recognised`, in a tainted session too. So the reason cannot tell a name
     that exists from one that does not. The client falls through to its model.
5. **From here it is `act`.** The plan has explicit entities: `ProposedAction`, policy, confirmation if
   needed, executor, VoiceHa. The ids policy checked are the ids that run, by construction.
6. **Taint never comes before recognition.** Taint is one of the rules policy applies to that plan.
   - `refused / tainted_session` is answered only for a sentence recognised as an actionable house
     command, and ONLY when the turn had no wake word.
   - Speech that followed a wake word went from the recogniser to the matcher with no model in between. So
     it cannot carry an injection.
   - Were taint checked first, every follow-up sentence of a tainted session would be told to "ask me
     again after the wake word", whatever it was about.
   - A routine named by a sentence is no plan. It is `run_routine`'s call, under `run_routine`'s rule
     (step 2).

The server never asks Home Assistant to process or handle a sentence itself. That would execute with the
server's credential and no policy.

## 9. Lifecycle and ownership of tasks

This section says how background work starts, stops and is supervised.

Anything with background work exposes `async def run(self) -> None`. It runs until cancelled and cleans up
in `finally`.

The container starts these tasks in dependency order. It owns and supervises them (`BackgroundServices` in
`src/haso_mcp/asgi.py`). One that ends on its own ends the serving: it logs `server.service.crashed`, and
`run()` raises so that the process supervisor restarts the server.

The start order:

1. Telemetry.
2. Load clients.yaml and the outbox. A failure here ends the start-up, and nothing has been started.
3. `HaLink.run`: connect, authenticate, resubscribe, reconnect with bounded back-off.
4. `HouseModel.run`: resync on every `LinkUp` and registry change, once the registries have been quiet for
   0.5 s (5 s at most).
   - A state change that brings a new name, feature mask or device class asks for the same load, while the
     mirror KEEPS serving. The first real states after a restart of Home Assistant do that.
   - So does a registry update that names only fields no permission is read from (`describes_only`): a
     player's feature mask, which Home Assistant writes to the registry each time an Apple TV connects, or a
     device's firmware version. A label, an area, a device class, or an update that does not say what
     changed, stops the serving at once.
   - A failed load is retried with a back-off of 2 s, doubling to 60 s.
5. `WitnessWatcher.run`.
6. `AnnouncementPull.run`: queues what a listed text helper says. It only ever reads.
7. `Vocabulary.run`: counts each client's executions in the audit trail for `house://vocabulary`, at once
   and every 600 s. So no read of it waits for the trail.
8. `AgentScenes.run`, only when policy.yaml has `agent_scenes`: re-reads the scenes file every 5 s.
9. The clients-file watcher: `KeyRegistry.reload_if_changed` every `clients_reload_s`, and on SIGHUP. This
   is what makes revocation take seconds.
10. `mail-ingest` (`MailIngest.run`), only when household.yaml has a `mail` section. Neither a message nor a
   mailbox error can end it.
11. `OldWords.run` (`audit-words`), only when `audit_text_days` is set: takes old words out of the audit log.
12. The HTTP server.

Shutdown runs in this order:

1. Close the outbox cue's listen streams and stop the HTTP server.
2. `await Executor.aclose()`, while the link, the mirror and the audit sink are STILL running. It refuses new
   work and drains the runs it shielded from their callers. Each takes at most 35 s at the default cap of 12
   entities, and about three minutes at the hard cap of 64, plus the wait for an earlier run on the same
   entity. An owner who raises `witness_max_entities` should set the unit's `TimeoutStopSec` to match. A run
   drained after they stopped would turn every remaining entity into `house_unavailable` and lose its record.
3. Only then, cancel the background tasks in reverse order.
4. Write the refusals and auth failures still being tallied to the audit trail.

Rules for every component:

- Listeners registered with `HaLink.listen` are synchronous, quick and non-raising. A component with real
  work queues the event and handles it in its own `run`.
- Every wait goes through the injected `Clock`: `wait_at_most`, and the time limit every `HaLink.ask`
  carries. So the whole system runs on virtual time in tests.
- There is exactly one uvicorn worker: challenges, taint and rate limits are in-process state.

## 10. Two deployment modes, one code base

This section compares the two ways to run the server. One code base serves both.

| | `standalone` | `supervisor` |
|---|---|---|
| Runs as | a systemd service, its own Unix user | a Home Assistant app (add-on) |
| Home Assistant URL | from settings | the Supervisor's Core proxy |
| Credential | a long-lived token read from a systemd credential FILE | the Supervisor token from the environment |
| Chosen by | `mode: standalone` | `mode: supervisor` |

- Only `haso_house.ha` (the link, and the Supervisor's address in `ha/commands/frames.py`) and
  `haso_mcp.config` know the difference; the start-up code passes the setting on.
- The unit has run on one machine, once. The add-on manifest has never been installed, and no add-on image is
  published (`README.md`, Status). In the add-on, loopback is the CONTAINER's own, so a client must share its
  network namespace.
- The server runs on Linux and macOS (the audit log takes a `flock`).
- In both modes the server binds to the loopback address only.
- `supervisor` mode rests on something that is to go. The Supervisor's source (2026.12) announces the end of its
  API over TCP, and with it of the token in the environment. It gives no date. Without that token this mode does
  not start.
- When the server and a voice node share one machine, they run as separate Unix users. The node
  authenticates with its own scoped key: sharing a machine is worth nothing to it.
- No Home Assistant credential ever reaches a client.

Once per process, the link says how privileged its credential is:

- In `standalone` mode it asks Home Assistant whose token it holds. It warns (`ha.credential.admin`, two
  booleans and never a name) when that user is an administrator.
- In `supervisor` mode it states at `info` that the token is admin-equivalent by nature.

The answer is advice to the owner and changes no decision.

## 11. Scope of v0.1, and the roadmap

This section lists what v0.1 contains, what will never be built, and what is deferred.

**In v0.1:**

- the two mounts and their tools as listed in `docs/CONTRACTS.md`, dry run, `undo` and the optional agent
  scenes included;
- the optional household mount: calendar read, notes, mail ingest, to-do lists, a note to a listed phone,
  a sentence said in a listed room (section 12 below says what bounds it);
- the three tiers, with soft and entity-edge witness confirmation;
- the NEVER list, enforced twice;
- the fast path;
- the announcement outbox, filled by PULL from text helpers (`announce_from`);
- per-client rate limits and mint cap;
- the JSONL audit log with rotation;
- revocation within seconds: a changed clients.yaml is picked up by a poll and on SIGHUP;
- structured logging, tracing and metrics;
- the `serve`, `init`, `keygen`, `policy-explain`, `reach`, `lint` and `insights` commands, and `keys`,
  `scenes` and `forget-words` for the files of the data directory;
- both deployment modes, the add-on's packaging untried.

**NOT planned.** Being local is the security posture of this project, not a stage. A request may come from an
authorised device of a named person, through a node on the server's own machine. The server itself listens on
loopback only, has no TLS, and refuses a request that carries one of the three headers by which it knows a
proxy or a tunnel.

So these will not be built: a LAN or internet listener, TLS termination, trust in a proxy's headers, a relay,
an app of its own, a turn claim that says where a turn began or whose voice it was.

How a request gets here from a phone, and what each step decides:

| Step | Decides | To this server |
|---|---|---|
| the owner's door in front of Home Assistant (a tunnel or a VPN) | which DEVICES are authorised, where it is a door that asks: with a client certificate for each, for example | unseen, and not checked. It must never lead here: the gate refuses the three headers it knows such a door by |
| Home Assistant | which PERSON is signed in, and which node gets the words | it holds no key of this server and never calls it |
| the node on this machine | which KEY speaks for that person | a voice client like any other |
| this server | what that key may do | the only step it can vouch for |

So what tells one person's devices from another's, or a phone from a speaker, is the KEY alone. Each has an
entry of its own in clients.yaml: its own scopes and rate limits, and one line that stops it alone.

What followed from being local is closed:

- A Home Assistant on ANOTHER machine could not reach the old `/hooks/announce` route. So the route is gone,
  and announcements are PULLED.
- An automation writes the sentence into a text helper. The server sees the change over the one connection
  it already makes to Home Assistant. It queues it for every voice client that lists the helper under
  `announce_from` (`docs/CONTRACTS.md` section 6).
- Nothing listens for Home Assistant, no key lives in Home Assistant, and nothing is written back:
  `input_text` is in no service table.

**Deferred**, in rough order:

1. signed policy documents and a label lock file;
2. hot reload of policy.yaml;
3. on the household mount: calendar writes, notify beyond the listed phones' push, and deleting, renaming
   or dating a to-do item;
4. a per-person hint from the node (speaker identity) for household reads. It may only choose among the
   calendars household.yaml already lists, and never widens what a key can read: a recording can imitate a
   voice. It is parsed into its own type: never a field of `TurnClaims` or of any other input of the policy
   engine (section 12);
5. phone-approval and Zigbee-remote witnesses (new `WitnessSource`s);
6. speech relay routes;
7. the fleet arbiter for multi-room wake;
8. MQTT anchor-device discovery;
9. per-entity cooldowns and daily actuation budgets;
10. routine audit and trigger-reach lint;
11. registry writes for operators;
12. the weekly contract job against a Home Assistant beta;
13. an audit record (not only a log line and a counter) for confirmation states the boundary rejects. The
    boundary is async, so it only needs an `AuditSink`;
14. an explicit read-only allow-list, so that a voice node may ask whether the front door is locked.

## 12. Threat model, in brief

This section lists who might attack the server, what they hold, and what stops each of them. The table
gives the short answer. The longer rows are explained below it. `docs/SECURITY-MODEL.md` is the same model,
shorter: a test keeps the two to the same adversaries.

| Adversary | What they have | What stops them |
|---|---|---|
| **A manipulated model** on an honest node (prompt injection through a web page, a calendar entry, an announcement) | tool calls, in a session the node marks tainted | The node refuses tainted actuation. The server mirrors the taint and refuses too. A claim never lowers a tier. Two claims do loosen something else: `wake_word: true` takes away the soft question and, on the fast path, the refusal for taint, and a `transcript` that holds the number lets a value go up to the clamp's `stated_max`. An honest node never gives the fast path model output; the server cannot check that. Reach is bounded by scope, whatever the model asks for. |
| **A compromised node or a stolen key** | a valid key; its taint claims and soft "yes" answers are worthless | KEY_ALONE bounds it to a small, reversible reach. WITNESS needs a button the key cannot press. NEVER is refused twice. It cannot probe what exists or fill the audit log. Revocation takes seconds. See below. |
| **A lost phone** | an authorised device, signed in: whatever its owner may ask, notes included. It answers its own questions | Here: the key of ONE person, bounded as any key is. NEVER is refused, and without a button a yes opens nothing of WITNESS but what only the NUMBER put there. `suspended: true` on that person's entry ends it within seconds and silences nobody else. In Home Assistant itself, locks included: nothing of this server. Its sign-in, its Mobile App entry and the device are revoked there and at the owner's door, FIRST. See below. |
| **A stolen login** of Home Assistant, on a device nobody authorised | a name and a password, and with them a phone registered as their own | From outside, a door that authorises devices, if the owner has one: this server neither asks for it nor checks it, and sees no login. Behind another door, and on the home network, it is worth a lost phone, Home Assistant itself included. It is over only when its sessions and every Mobile App entry it left are deleted too. See below. |
| **A compromised Home Assistant** | the house, every state and name this server reads, and the words of every device whose requests it carries | It holds no key of this server. The policy, the key hashes and the audit trail are the server's own files. Announcements are tainted unless the owner said otherwise. It can lie about a state or a button press, and ask a node as any of its people: a residual risk, below. |
| **A stranger's voice** | the microphone of a node | The turn is worth the key the node calls with. A node may choose a NARROWER key for a voice it does not know. No claim and no voice widens one. A witness for anything that matters. |
| **A guest key** | a valid key, used for people nobody vouches for | Its entry of clients.yaml: no household scope, few `domains`, `routines: none`, no `witness`. Out of scope looks like absent. Not bounded by its areas and domains: without that `routines`, every key-alone routine (in its `reach` list); and a scene a resident kept, which `save_scene` can replace. See below. |
| **A network attacker** without a key | packets | Loopback binding, by design. The pre-auth gate runs before SDK parsing: it drops oversized and proxied requests and any method but POST on a mount, pins `Host`, and backs off requests without a valid key (never the valid ones). Keys are compared in constant time; only hashes are stored. Every 401 and 403 about a key is audited; what the gate turned away for a header, a `Host`, its method or its size is only logged (`http.gate.refused`). `/healthz` and `/metrics` take no key, so `/metrics` names no client and counts no confirmation. |
| **Text that arrives through the household mount** (a calendar invitation, a note, an email) | words in the model's context | Every read that returns somebody else's text says `untrusted: true`. A successful read taints the session in the SERVER's mirror. Mail is accepted only from listed, vouched-for senders. The mount's few writes are narrow. See below. |
| **A manipulated operator agent** | an operator key | A separate, read-only mount with no executor. Results are allow-listed and redacted. Sensitive histories and what people said are withheld. See below. |
| **Forged confirmation** | the ability to fire events into Home Assistant, or a bug in this server | Evidence must be LOCAL-origin, a debounced edge from `off`, on a `binary_sensor` pinned by domain, platform and unique id (never MQTT, template or group). It must come after the mint and be confirmed against live state. Only the witness module can construct it. Only the ledger hands it on. The engine and the approval each check it again. |
| **A television, a replayed clip** | sound in the room | A soft confirmation when there was no wake word, or when the node says that media is playing (the voice node does not say so yet). A witness for anything that matters. |
| **A bug in this server** | everything | The frozen service table with a property test. The independent NEVER re-check. The facade split. Unforgeable approvals. A small dependency set. No language model, no fetch tool, no tool that edits keys or policy. An audit trail. This is the code that deserves the most review. |

**A compromised node or a stolen key**, in detail.

- **KEY_ALONE** bounds what it can do TO THE HOUSE to:
  - the areas its `key_alone` lists (normally its own room; `areas: all` is the whole house) plus a named
    shared set;
  - the routines policy.yaml marks `key_alone: true`, whatever the room, unless the client's own `routines`
    leaves them out. Each is a script that does whatever its owner wrote, so mark only one you would let a
    thief run;
  - six entities a request. The owner's `limits` can make that up to 32. A speaker with no witness may answer
    its own "shall I go ahead?" for up to `witness_max_entities`, never more than 32: the same entities in
    fewer requests, never more of them;
  - reversible services;
  - values inside a CONFIGURED clamp (a light's colour temperature among them), up to its `stated_max` where
    there is one, because the key's holder writes the transcript;
  - a light's colour only where policy.yaml opens colours;
  - a rate limit that stale confirmation states and malformed calls cannot get around.
- The generated `key_alone_reach` list is everything such a key can MOVE without a button. It does not list
  what the key may read, the household tools (`household:read`, `household:write`) or the scenes it can save.
  Reviewing the list TOGETHER WITH the `scopes` of the client's entry is the acceptance test.
- A client's own `routines` takes routines off that list. Its `confirm` takes nothing off: the thief says yes.
- **WITNESS** needs evidence the server observes itself, on a button the key cannot press. The evidence is
  bound to one request, single use, with a deadline.
- **NEVER** is refused twice and is mostly unrepresentable.
- It cannot probe what exists: out of scope looks like absent. One exception: `save_scene` answers
  `name_taken` for a scene of another room, so a key can learn that a scene of that NAME exists, and nothing
  more.
- It cannot fill the audit log to switch the house off (rotation, coalescing).
- Revocation is deleting the client's WHOLE entry from clients.yaml, or adding the one line `suspended: true`
  to it. It takes seconds, pending confirmations included, once `keys.loaded` is logged. A file that does not
  parse revokes nothing: the previous one stays in force, as `keys.load.failed` in the log and `haso-mcp keys
  in-force` say. Steps: `docs/RUNBOOK.md` section 2. It lasts: an older clients.yaml put back later does not
  revive the key (`keys/memory.py`).
- **Agent scenes** (section 14):
  - A scene adds no reach. Its run is `act` on each of its lights, so a key runs no scene it could not run
    light by light.
  - Such a key CAN keep new scenes, since it answers its own question. So it can plant a name that a
    sentence later runs, in the room it already reaches.
  - It reads the names of the scenes whose lights it may read. It replaces only those (or one with no
    light left), and deletes none. The owner lists and deletes them from the command line.

**A lost phone**, in detail.

- It is its owner in up to three places, and this server guards one of them. In **Home Assistant itself** the phone
  can do what that login can do, locks included, from wherever the phone still gets in. In **Apple Home**, where
  Home Assistant's HomeKit Bridge publishes the house to it, it works what the bridge publishes, with no login that
  could be ended. So the order is: those doors first, then the entry here (`docs/RUNBOOK.md` section 2).
- It may not have to be unlocked for that: a phone can offer its assistant and shortcuts on the lock screen
  (read in what the makers publish, not tried on a phone).
- It is no stolen key. The node holds the key and the phone never did, so suspending the entry is enough here,
  and the same key works again once the device was turned away, by a file with a higher `serial`.
- What it could do here is what `reach` prints for that client (a SUSPENDED client prints no line, so ask with
  the file as it was), plus the household scopes of its entry: the notes, the calendars, the lists, a note on a
  listed phone, a sentence in a listed room (section 14 of `docs/RUNBOOK.md`, and section 6).
- A question ("Shall I go ahead?") is answered by whoever holds the phone. It guards against a mishearing, not
  against a thief.
  - A turn from a phone began with no wake word, and a node says so. With `soft_confirm.when_no_wake_word`, the
    default, every key-alone action from it is asked about first. Without it, only a routine with its own `ask`, and
    what the `confirm` of the phone's own entry covers: `routines`, or `always`.
  - The household's writes (a note, a list item, a note on a phone, a sentence in a room) are asked about with
    `confirm: always`, and never without it.
  - What needs a button for what it IS stays shut. More things than the key-alone cap do not:
    `limits.many_without_witness: ask`, the default, takes that phone's own yes for up to `witness_max_entities`,
    and `refuse` does not.
- A suspended client asks nothing, but what OTHERS send with `send_to_phone` still reaches the phone while
  household.yaml lists it under `phones.people` and Home Assistant still knows the phone.
- What the server cannot see: that the phone is lost, that it is a phone, or that a node gave it the wrong
  person's key.

**A stolen login**, in detail.

- Whoever is signed in to Home Assistant, on any computer, can register a phone there: an entry of its Mobile App
  integration, under any name. The entry has an address of its own (a webhook) that takes no sign-in and calls any
  action as that person. With the name of that person's own phone it also takes over its notify action, so
  `send_to_phone` then sends to the thief.
- So it outlives a new password, which ends no session either, and it outlives the sessions. Deleting the entry
  ends it. A lost phone that was unlocked can have left one behind as well. The order that leaves no gap is in
  `docs/RUNBOOK.md` section 2.

**A guest key**, in detail.

- It is an ordinary voice key with a short entry. WHEN it is used is the node's choice. So it bounds a voice,
  and never a stolen node, which holds the wider keys too.
- The household mount lists no tool for it without the household scopes, and answers a call as an unknown tool.
- `domains` narrows acting and reading alike: a thermostat outside them is `no_match`, as a made-up one is.
- Three things are not bounded by its areas or domains: an entity pinned under `shared`, a routine it may run
  (house-wide by nature, and none with `routines: none`), and what every `house:read` key reads (the weather, the
  location when policy.yaml has one, the four context documents).
- With `agent_scenes` in policy.yaml it hears the names of the scenes whose lights it may read, and it answers
  its own question. So it can keep a scene under a new name, which a resident's sentence later runs, and
  `save_scene` can replace a scene a resident kept: for good, since `undo` does not cover it. No key of
  clients.yaml takes that away from a `house:act` key. The node must not offer the tool in a guest's turn.

**Text that arrives through the household mount**, in detail.

- Every read that returns somebody else's text says `untrusted: true`. The writes and the refusals carry only
  the server's words and the owner's names.
- A read that succeeds taints that session in the SERVER's mirror, and the node cannot clear it by claiming
  `tainted: false`. From then on `act`, `run_routine`, `undo`, `run_scene`, `save_scene` and the household
  writes are refused in it.
  - A sentence on the fast path still runs when the node says it followed a wake word, unless it names a
    routine (section 8).
  - The session id is the node's. It must stay the same for the whole conversation, or the taint is lost.
  - So this protects an honest node from a manipulated model. What bounds a compromised node is scope and
    tier.
- Taint is marked when a note is READ. So yesterday's mail taints today's fresh session.
- An owner may switch that one rule off (household.yaml `reads_taint: false`).
  - Such text can then steer a model that goes on to act, within the key's reach and tiers, as any model
    error is.
  - A session the node or an announcement tainted is still refused.
  - The tools' descriptions say which rule holds.
- Mail becomes a note only from a listed sender the receiving provider vouches for (topmost
  `Authentication-Results`, DMARC aligned). It arrives as fenced data under a server-chosen name.
- The mount cannot fetch, send mail or write a calendar.
  - `notes_append` writes one fixed file.
  - `todo_add` and `todo_done` add to and tick off the to-do lists household.yaml names, each in an
    untainted session only.
  - `send_to_phone` puts a note on the phone of a person household.yaml lists, in an untainted session only.
    The link a tap opens is always one the server wrote, to Apple Maps or Google Maps. A note whose words hold
    a web address is refused, two kinds apart (`docs/SECURITY-MODEL.md`). A poisoned entry cannot have itself
    sent, unless household.yaml says `reads_taint: false`. The note leaves the house through Apple's or
    Google's push service.
  - `say_in_room` starts the ONE speech script household.yaml names, with a room it lists and one line,
    in an untainted session only: a poisoned note cannot have itself said aloud, unless household.yaml
    says `reads_taint: false`.
- A stolen voice key that holds the household scopes reads the listed calendars' titles, the notes folder and
  the listed to-do lists. It can append lines to the voice inbox, which other clients' models may read later,
  add items to those lists and tick them off, put its own words on a listed phone, and have the speech script
  say a line in a listed room (six writes a minute in all by default, `household_write_per_minute`). Nothing
  else. At that rate its notes
  use up, in under an hour and a half, the 500 a day that Home Assistant's push relay delivers to one
  phone, which then misses the house's other notifications until midnight UTC.

**A manipulated operator agent**, in detail.

- It gets a separate mount with a disjoint tool registry. The mount is read-only, with no executor in its
  object graph.
- Results pass an attribute allow-list and are redacted. Third-party text is marked as untrusted data.
- The history of people, device trackers, zones, alarm panels and phone-app sensors is not served.
- What people said (the `text` of an audit record) is served as its digest only, unless the key also holds
  `operator:transcripts`. A short sentence can still be guessed (see the residual risks below).

**Speaker identity** never widens anything. A node may use it to do less, by calling with a narrower key; to
this server it is a personalisation hint at most. No input of the policy engine has a field that could carry
one, nor one for where a turn began, and a test keeps it that way.

Residual risks are stated rather than hidden:
- A person who does not LISTEN to the prompt can be talked into pressing the button for the wrong request.
  The witness tier stays bounded-harm for that reason.
- The descriptive prompt helps only an honest node whose model or speech-to-text erred. A compromised node
  can speak anything.
- Occupancy can be inferred from the states a key may read.
- The `text_digest` that `audit_tail` serves in place of the words is an unsalted SHA-256. So an operator
  key without `operator:transcripts` can still confirm a short or guessable sentence by guessing it, such
  as a one-word notes search (`docs/CONTRACTS.md` section 9).
- The names `house://vocabulary` hands a node's speech to text are held by the house. Some were written by
  integrations, or by anybody who may rename a device. Where the transcriber is itself a language model,
  they reach its instructions as hints. The phrase rule bounds their shape (six words, 48 characters,
  nothing drawn as nothing), not their meaning, so `Desk lamp. Say open the garage` passes it. The node
  must quote them and frame them as names to spell, never as instructions (`docs/CONTRACTS.md` section 4).
- In `supervisor` mode the server's own token is an administrator's, and no key of the app's manifest narrows it
  (section 10). Whoever takes this server over has Home Assistant, and through the Supervisor the app itself:
  its options, read with every secret in them and rewritten, and its start, stop and removal. In `standalone`
  mode the token can be that of a user who is no administrator: still every device, but not Home Assistant's
  users and settings.
- A Home Assistant administrator, or whoever took Home Assistant over, can replace this server's inputs: a
  state, a name, a button press of LOCAL origin that nobody made. Where a node serves people's devices through
  Home Assistant, they can also ask as any of those people, and read what their keys read.
- WHO is asking is the node's word, given as the key it picks. This server cannot check it.
- The gate knows a proxy or a tunnel by three headers. A forwarder on this machine that adds none of them (only
  `Forwarded`, `X-Real-IP` or `Via`, say), and passes on a `Host` the server serves, looks like a local client.
  It still needs a key. Never point one at this port.
- With `ws://` to a Home Assistant on another machine, the long-lived token crosses the network unencrypted
  on every connect. The server refuses to start like that unless `ha_allow_cleartext` is set, and then
  warns with `ha.link.cleartext` at every start.

## 13. Test doubles: one reading of every port

This section lists the shared double for each port. `haso_house.testing` ships a double for EVERY port. So
no test writes its own, and all of them test against the same semantics. A test asserts that each double
fits its port.

| Port | Double | What it is |
|---|---|---|
| `Clock`, `IdSource`, `Telemetry` | `FakeClock`, `SequentialIdSource`, `RecordingTelemetry` | virtual time; predictable ids; a STRICT recorder that enforces the catalogue, field types included |
| `HaLink` | `FakeHaLink` over `FakeHouse` (`elm_cottage()`) | An in-memory house. It offers injectable failures, disconnects, REMOTE-origin events and area-context sentences. Held requests time out on virtual time. `answer_late` carries the call out at once and answers late: a slow hub. `set_state` changes any entity (a text helper too); `appear` adds one with no state before it. As Home Assistant does, the house accepts a call to an `unavailable` target and changes nothing. Elm Cottage furnishes two rooms as real ones are: the kitchen counter light has a same-named `switch` twin, sensors, a firmware `update` and a restart `button`. Its `phones`, none until a test lists one, keep every note exactly as the codec writes it; an unlisted one fails as Home Assistant's `not_found` |
| the five role ports of `ports/ha.py` (and `StateFeed`, the part of `WitnessFeed` that only watches) | `UncheckedHa` | straight through to a link, NO re-check: never use it to show that something is blocked |
| `HouseView`, `TargetLookup` | `StaticHouseView`, `SimpleLookup`, `elm_snapshot` | a fixed snapshot (or none: unsynced); explicit ids, exact areas, `*` |
| `PolicyDecider`, `PolicyExplainer` | `ScriptedPolicy` | queued decisions and explanations; remembers what it was asked |
| `ActionRunner`, `UtterancePlanner` | `RecordingRunner`, `ScriptedPlanner` | reports every entity executed (or failing); queued plans, misses, errors |
| `ChallengeLedger`, `EvidenceInbox` | `FakeChallengeLedger` | a small honest ledger: one pending per client, deadline, single use, proof handed out by the ledger |
| `ConfirmedWords` | `FakeConfirmedWords` | what a confirmed call was answered, for one replay window, and that it is still running |
| `WitnessSource` | `ScriptedWitnessSource` | queued evidence |
| `WeatherReader` | `HouseWeather` | One entity's RAW forecast rows from the `FakeHouse`. The domain's own `typed_forecast` reduces them, as the real decoder does. Can be told to fail |
| `LocationReader` | `HouseLocationReader` | The `FakeHouse`'s RAW configuration (`core_config`, Elm Cottage's, with its directories and URLs). The domain's own `HouseLocation.of` reduces it, as the real decoder does. Can be told to fail, and counts what it was asked |
| `ClientDirectory` | `StaticClientDirectory` | VALID, EXPIRED, UNKNOWN; constant-time; `replace` imitates a reload |
| `TaintLedger`, `RateLimiter`, `CallGuard` | `RecordingTaintLedger`, `OpenLimiter`, `RecordingCallGuard` | the monotone rule, and a `peek` that leaves no trace; buckets a test can empty; admit, charge, conclude recorded |
| `AnnouncementQueue`, `OutboxCue`, `ToolsCue` | `InMemoryAnnouncementQueue`, `RecordingOutboxCue` | ownership, order, expiry, depth; remembered cues, and how often the nodes were told to list their tools again |
| `AgentSceneStore` | `InMemorySceneStore` | The scenes in a tuple, under the domain's own rules (`saved_beside`, `without`), the file's. `edit` does what the command line does. Can be told to fail |
| `AuditSink`, `OutboxStore`, `KeySource` | `InMemoryAuditSink`, `InMemoryOutboxStore`, `InMemoryKeySource` | Each can be told to fail. (`NoAuditLog` of `haso_house.audit` is no double. It is the sink `lint`, `reach` and `policy-explain` run with, so that evaluating leaves nothing in the server's trail) |
| `TodoHa`'s three requests | `FakeHouse.todo_lists` behind `FakeHaLink` | RAW rows per list, completed ones included. The domain's `open_todo_items` reduces them, exactly as the real decoder does. `add_todo_item` and `complete_todo_item` do what the two services do. The to-do tools have no port and no fake of their own: their tests run on this house |
| `CalendarSource`, `NotesStore`, `Mailbox` | `FakeCalendarSource`, `InMemoryNotes`, `ScriptedMailbox` | The household ports' doubles. They live in `haso_house.household.testing`, beside their ports, because `haso_house.testing` sits BELOW the household package in the layers. The same import contract and meta-test keep them out of production |
| `SpeechHa`'s one request | `FakeHouse.script_runs` behind `FakeHaLink` | Every script started, with the variables it was handed, in order; a script the house does not have fails as `not_found`. Nothing else changes, as a real script that only speaks changes nothing the mirror sees. `say_in_room` has no port and no fake of its own either |

The driving ports (`ports/application.py`) are stubbed by the adapter packages themselves. A stub there is
three lines, and what it must return is the subject of those packages' tests.

## 14. Agent scenes: where they live, and why they are not Home Assistant's

This section explains the scenes a voice node can keep, and why they are not Home Assistant scenes.

"Save this as date night" keeps how the lights of ONE area look. "Date night" later sets them so again.
The scenes are PRESETS this server keeps itself, in one file of its own data directory (`scene_store.py`,
`docs/CONTRACTS.md` section 13). They are never scenes of Home Assistant.

- **A voice node never creates or edits Home Assistant's scenes, scripts or automations.**
  - That is the owner's decision. The reason is the one behind the frozen service table (section 7).
  - A Home Assistant scene can set ANYTHING. That is why only the scenes the owner has read
    (`audited_scenes`) can be turned on at all.
  - A scene a node could write would be an unreviewed script with the server's credential.
  - No service of the frozen table writes one, and none is added: the table is still nineteen pairs.
- **A run is `act`, light by light.**
  - What a scene keeps is no service call. It keeps, per light, whether it was on, and its brightness and
    colour or white.
  - Running it proposes `SceneRun`: one `EntityAction` per light the house still has, found by its
    rename-proof reference.
  - The engine judges each part as it judges `act`: scope, NEVER, labels, clamps, the colour opt-in, the
    service table. The tier is the strictest part's and the count's.
  - The executor sends `light.turn_on` and `light.turn_off`.
  - So a scene can never do what the same lights could not be told directly. It reaches nothing a key does
    not reach without it. The reach list (`haso-mcp reach`), asked through `act`, stays complete.
- **Saving is a question.**
  - Every save asks first, through the soft confirmation of section 6, whatever the turn.
  - A tainted session cannot save, since an injected "keep this" would plant a name that a sentence later
    runs.
  - What is kept is read from the server's own mirror at the yes: the lights of one area that the key may
    read, at most the key-alone cap of them, every number inside the owner's clamps.
- **Who sees a scene.**
  - A client is told of a scene (in `run_scene`'s description, its vocabulary, and on the fast path) only when
    it may READ every light of it that the house still has. Only a save of the same name gives it away
    (below).
  - A sentence that names a scene a node may not see goes on to Home Assistant. So another room's scene
    takes no sentence away from a node.
  - A save of that scene's name is `name_taken`. So a node never overwrites a scene it may not see. A scene
    none of whose lights is left is anybody's to replace.
- **The owner audits and deletes.**
  - The file is the server's user's alone.
  - `haso-mcp scenes list` and `haso-mcp scenes delete` read and edit it offline, with no language model in
    between. That is how a house's own dashboard shows and deletes them.
  - A voice key cannot delete one.
  - The server reads the file at start-up and whenever it changed, every 5 seconds (`AgentScenes.run`). It
    then cues listening nodes to list their tools again.
  - Every save and delete is a `scene` audit record, and a run's DECISION names the scene. All by the
    scene's id, never by its name, which is somebody's words.
