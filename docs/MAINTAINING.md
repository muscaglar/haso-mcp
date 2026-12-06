# Maintaining haso-mcp

For the person who opens this repository alone, in a year, to fix or add something. In a hurry? `AGENTS.md` is the
one-page version: commands, map, gates. This tells you where to look; it does not repeat the other documents:

| Question | Document |
|---|---|
| I have twenty minutes and want the picture first | `docs/walkthrough.html`, which `tests/meta/test_walkthrough.py` holds to the code |
| Why is it shaped like this? What is the threat model? | `docs/ARCHITECTURE.md` |
| What may a client, an operator or a file rely on? | `docs/CONTRACTS.md` |
| What does every log event, span and metric mean? | `docs/TELEMETRY.md` |
| What are the coding rules CI enforces? | `docs/ENGINEERING.md` |
| Something happened in production: what do I do? | `docs/RUNBOOK.md` |

Two import packages live under `src/`: `haso_house` knows about a house and imports neither the MCP SDK nor a web
framework; `haso_mcp` is the MCP and HTTP adapter plus the one composition root. The package map with one line per
module is `docs/ARCHITECTURE.md` section 3. Every package is imported from its root
(`from haso_house.domain import X`), so you may reorganise the inside of one without touching its users.

## 1. How a request flows, stage by stage

An `act` call from a voice node, top to bottom. Each stage takes a typed value, logs one event about what it decided
and records one span, so the log of one `request_id` reads as this table. The reasons: `docs/ARCHITECTURE.md` section 5.

| Stage | Where | Hands on | Logs | Spans and metrics |
|---|---|---|---|---|
| Gate: body cap, proxy headers, `Host`, back-off; every 401 and 403 classified once | `src/haso_mcp/gate.py`, `src/haso_mcp/auth_journal.py` | the request, untouched | `http.gate.refused`, `auth.failed`, `auth.backoff`; `http.request.rejected` for any other 4xx the app answers (a protocol refusal, an unknown path) | span `http.request`; `haso_http_requests_total`, `haso_gate_refusals_total`, `haso_auth_failures_total` |
| Key to principal; which tools this key may see; crash and denial reports | `src/haso_mcp/auth.py` (`StaticKeyVerifier`, `MountDoor`) | a `CallContext` whose client comes from the KEY; binds `request_id`, `client_id`, `client_kind`, `tool` | `tool.call.denied`, `tool.call.crashed` | span `tool.call`; `haso_tool_denials_total` |
| Turn claims and arguments | `src/haso_mcp/voice_server.py`, `src/haso_mcp/arguments.py`, `src/haso_mcp/schemas.py` | an `ActRequest` and `TurnClaims` (unusable claims read as tainted) | none: a bad argument becomes an ordinary `refused / invalid_arguments` answer | - |
| Admission: suspension, scope, rate bucket, taint ledger; at the end, the TOOL_CALL audit record | `src/haso_house/usecases/admission.py`, `src/haso_house/taint.py`, `src/haso_house/ratelimit.py` | admitted, or a concluded refusal | `taint.raised`, `taint.claim.contradicted`, `ratelimit.limited`, and `tool.call.finished` for EVERY answered call; an abandoned one leaves `tool.call.abandoned` (`src/haso_mcp/auth.py`) | `haso_tool_calls_total`, `haso_tool_call_duration_seconds`, `haso_tool_refusals_total`, `haso_rate_limited_total` |
| The one actuation path | `src/haso_house/usecases/control.py`, `src/haso_house/usecases/actuation.py` | a `ProposedAction` and an `ActuationRef`; binds `decision_id`, `challenge_id`; writes the DECISION audit record BEFORE anything runs | `audit.write.failed` when it gave up on a write; `undo.remembered` after a run: what `undo` could now put back | - |
| Resolve the selector on one snapshot; never truncates. A described request (a name, a room) means what the action can act on: `domains_of` in `src/haso_house/service_table.py` | `src/haso_house/house_model.py`, `src/haso_house/resolver.py` | every matching `Entity` | `resolver.resolved` (debug) | span `resolver.resolve`; `haso_resolver_duration_seconds` |
| Policy, in the order it runs: size; per target scope, NEVER, clamp, service table, audited scenes and scripts, tier; then taint, and the confirmation owed | `src/haso_house/policy/engine.py`, `src/haso_house/policy/planning.py`, `src/haso_house/policy/rules.py`, `src/haso_house/service_table.py` | a `Decision`: `Approved` (the only way to an `ApprovedAction`), `NeedsConfirmation` or `Refused` | `policy.decision`, `policy.never.blocked`, `policy.clamped` | span `policy.evaluate`; `haso_policy_decisions_total`, `haso_never_blocks_total{layer="engine"}` |
| Confirmation, when owed: mint, long-poll, consume; evidence from Home Assistant only | `src/haso_house/challenges.py`, `src/haso_house/witness.py`, `src/haso_mcp/confirmation.py` | an input-required round to the client, later a `ConfirmedChallenge` | `challenge.*`, `witness.evidence.*`, `confirmation.requested`, `confirmation.state.rejected` | span `challenge.wait`; `haso_challenges_total`, `haso_witness_evidence_total` |
| Execute: seal check, idempotency, one call per entity (the facade's 10 s limit, so a slow hub's late answer is a success; the executor's 11 s is a backstop; 35 s for the worst run; an `unavailable` target is a failed call and nothing is sent for it), shielded; the EXECUTION audit record | `src/haso_house/executor.py` | an `ExecutionReport` | `executor.finished`, `executor.call.failed`, `executor.idempotency.conflict`, `executor.forged_approval` | spans `executor.execute` > `executor.call`; `haso_executor_calls_total` |
| Last line of defence: own NEVER and audited-target re-check, the frozen (domain, service) table | `src/haso_house/ha/facades.py` (`VoiceHa`), `src/haso_house/domain/services.py` | the one actuating request, `CallService` | `ha.voice.blocked` (should never fire) | `haso_never_blocks_total{layer="facade"}` |
| The one connection | `src/haso_house/ha/link.py`, `src/haso_house/ha/commands/` (the only Home Assistant command strings) | the typed reply | `ha.request.failed`, `ha.request.timed_out` | span `ha.request`; `haso_ha_requests_total` |
| Answer | `src/haso_mcp/envelope.py` | the `ToolEnvelope` as MCP structured content | - | - |

The other entry points share the first four stages and then differ:

- `handle_utterance`: a sentence that names a routine of policy.yaml WHOLE is, before admission, made that
  routine's `run_routine` call by `FastPathService` in `src/haso_house/usecases/control.py` (`RoutineNames` in
  `src/haso_house/domain/policy.py`; `fast_path.planned` with `outcome: routine`). Any other sentence:
  `src/haso_house/fast_path/planner.py` and `intent_table.py` recognise WITHOUT executing
  (`fast_path.planned`, span `fast_path.plan`); the plan then takes the actuation path above.
- A call with `dry_run: true` takes the same path and stops in `_decide` of `src/haso_house/usecases/actuation.py`,
  after the DECISION record and before a challenge or the executor. It asks the taint ledger with `peek`, never
  `observe`, so a replay leaves the mirror as it was. `policy.decision` and `tool.call.finished` say `dry_run: true`;
  there is no `executor.*` line, and that is the proof.
- A call SENT AGAIN after it was carried out (same client, key and arguments, within 60 s, no confirmation
  state) stops right after admission: `AnswerMemory.recall` in `src/haso_house/usecases/answers.py`, asked by
  `_Call.answer` of `src/haso_house/usecases/actuation.py`, hands back the first answer. The log shows
  `tool.call.finished` with `replayed: true` and nothing between it and the admission: no `policy.decision`, no
  `challenge.*`, no `executor.*`. The memory is filled in `_carry_out`, beside `UndoMemory`.
- Agent scenes (only with `agent_scenes` in policy.yaml; wired in `src/haso_mcp/app/scenes.py`): `save_scene` is
  `src/haso_house/usecases/scene_saving.py`, which asks every time through the challenge ledger and keeps the
  lights through `AgentScenes` (`scenes.saved`); `run_scene`, and a sentence that names a scene the caller may see
  (`fast_path.planned` with `outcome: scene`), are `src/haso_house/usecases/agent_scenes.py`, which proposes a
  `SceneRun` (`act` per light) to the actuation path above. `AgentScenes.run` reads the file
  (`src/haso_house/scene_store.py`) in the background (`scenes.loaded`, `scenes.store.failed`); the commands are
  `src/haso_mcp/app/scene_commands.py`.
- `undo`: `ControlService.undo` in `src/haso_house/usecases/control.py` asks `UndoMemory`
  (`src/haso_house/usecases/undo.py`) what the caller's last action was, proposes its inverse as an ordinary
  `EntityAction`, and takes the actuation path above. Its records carry `undo_of`. After every run the memory logs
  what it made of it (`undo.remembered`), which is what a later `undo` answers from.
- `find`, `query`, the context resources: `src/haso_house/usecases/reads.py` (`reads.answered`, debug); what
  `house://vocabulary` names, and in which order: `src/haso_house/usecases/vocabulary.py`, whose
  `Vocabulary.run`, a background service, counts what each client ran; a read never waits for it. A row's
  `spoken` words come from `SpokenForms` (`src/haso_house/domain/spoken_forms.py`), handed in by
  `wire_spoken` in `src/haso_mcp/app/reads.py`, which the weather read and the agenda share.
- `weather` and `location`: `src/haso_house/usecases/weather.py` and `src/haso_house/usecases/location.py`,
  each over a read facade of its own (`WeatherHa`, `LocationHa`) and built only when policy.yaml has its
  key (`src/haso_mcp/app/weather.py`, `src/haso_mcp/app/location.py`); neither looks at the taint ledger.
- `node_hello`, the outbox: `src/haso_house/usecases/announcements.py`, `src/haso_house/outbox.py` (`node.hello`,
  `outbox.*`). An announcement is no request: `AnnouncementPull`, a background service in that use-case module,
  queues the NEW text of a helper listed under `announce_from` for each lister (`announce.pulled`, `announce.dropped`).
- The household mount (only with a household.yaml): `src/haso_mcp/household_server.py`, then
  `src/haso_house/household/service.py`, where `HouseholdDesk` admits, watches the session's taint and concludes every
  call (`household.*`); a successful read taints the session in `src/haso_house/taint.py`, unless
  household.yaml says `reads_taint: false` (`HouseholdConfig` in `src/haso_house/household/config.py`), and
  the tools' descriptions follow it (`household_descriptions` in `src/haso_mcp/descriptions.py`).
- The operator mount: `src/haso_mcp/operator_server.py`, `src/haso_house/usecases/operator.py`, and
  `src/haso_house/usecases/redaction.py`, which decides what may leave the server (`operator.read`).
- In the background: `src/haso_house/ha/link.py` (`ha.link.*`), `src/haso_house/house_model.py` (`house.sync.*`,
  `house.unsynced`), `src/haso_house/witness.py`, and the clients-file poll of `src/haso_house/keys/registry.py` (`keys.*`).

Everything is wired in ONE place, `src/haso_mcp/app/container.py` (the household mount's sources in
`src/haso_mcp/app/household.py` beside it); `src/haso_mcp/asgi.py` stacks the gate, the mounts and the plain routes;
`src/haso_mcp/app/cli.py` is the `haso-mcp` command. Telemetry goes through the `Telemetry` port
(`src/haso_house/ports/telemetry.py`); the production side is `src/haso_house/telemetry/`, and nothing else imports a
logging, tracing or metrics library.

## 2. How to add the common things

Whatever you add: a name a client, an operator or a dashboard can see (a tool, a reason code, a config key, a log
event, a metric) is a contract. Write it into `docs/CONTRACTS.md` or `docs/TELEMETRY.md` FIRST, and give it a
`CHANGELOG.md` line marked **contract**.

### A tool

Pick the sibling first. `find` is the smallest complete example of a read over the caller's SCOPE: follow
`EntryPoint.FIND`, `FindRequest` and `parse_find` through the files below and copy what you see. `weather` is the
example of a tool that reads ONE entity the owner names in policy.yaml (a house-wide entity has no area, and
`areas: all` never covers one): it has a use-case class and a facade of its own, and it also takes what
"A policy rule" says of a new policy.yaml key. Copy `act` only for a tool that changes the house.

1. `docs/CONTRACTS.md` section 3: a `#### ` heading for the tool whose FIRST `json` block is the input schema
   (`tests/mcp_plumbing/test_schemas.py` holds the code to it word for word), then tier behaviour, `detail` shape,
   reasons. `docs/walkthrough.html` states the number of tools and `tests/meta/test_walkthrough.py` counts them.
2. `src/haso_house/domain/calls.py`: a member of `EntryPoint` and its row in `_SPECS` (mount, scope, rate bucket).
   `EntryPoint` is also the `tool` metric label, so telemetry needs nothing more.
3. The request type: a frozen dataclass in the fitting module of `src/haso_house/domain/`, exported from
   `src/haso_house/domain/__init__.py`. It refuses its own bad values with `InvalidValueError`.
4. The driving port: a method on a Protocol in `src/haso_house/ports/application.py`.
5. The use case in `src/haso_house/usecases/`. It fixes `ctx.tool` itself (`replace(ctx, tool=...)`: admission and
   audit do not trust what the adapter wrote), starts with `CallGuard.admit` and ends with `CallGuard.conclude`, and
   it sees ports only. A tool that CHANGES the house never grows a path of its own: build a `ProposedAction` and go
   through `usecases/actuation.py`, so that policy, confirmation, the executor and the audit records apply unchanged.
6. The adapter: the schema in `src/haso_mcp/schemas.py`, the description in `src/haso_mcp/descriptions.py`, a
   `parse_<tool>` in `src/haso_mcp/arguments.py`, one row in `_routes` of `src/haso_mcp/voice_server.py`.
7. A method added to an existing use-case class (`ReadService`, `ControlService`) needs no wiring. A NEW class is
   built by a function in a file of its own, as `wire_weather` in `src/haso_mcp/app/weather.py` is, and
   `src/haso_mcp/app/container.py` only calls it: that module is close to the 500-line cap.
8. Tests: add the parser and the documented call to `PARSERS` and `DOCUMENTED` of
   `tests/mcp_plumbing/documented_calls.py` (`CALLS` follows by itself); the sweep in
   `tests/mcp_plumbing/test_arguments_sweep.py` then breaks it in every way it knows and holds your parser to the
   published schema. Test the use case against the doubles of `haso_house.testing`. Then search `tests/` for the
   sibling's name: the pinned lists that name it (`AGENTS.md` section 5 lists them) need yours.
9. By hand, no test asks: the module's line in `docs/ARCHITECTURE.md` section 3, the tool in `README.md` with an
   UNVERIFIED bullet under its status heading, and a section of `docs/RUNBOOK.md` if an operator has to set it up.

### An undoable action kind

What can be undone is ONE table, `_READERS` in `src/haso_house/usecases/undo.py`: per action kind, a reader that
writes the state an entity was in BEFORE the action as the action that leads back to it (a light that was off reads as
`turn_off`, a volume of 0.3 as `set_volume 30`). To make another kind undoable, add its row; if no existing action
kind can restore that state, it is not undoable and needs no row. The prior state is read from the mirror's snapshot
in `_carry_out` of `src/haso_house/usecases/actuation.py`, just before the executor runs. Do not give undo a path of
its own: the inverse goes through policy like any `act`, which is what keeps it from being a way round scope, NEVER,
clamps, the witness tier and the taint rule. The scenarios are in `tests/e2e/test_dry_run_and_undo.py`: add a row for
the new kind to `test_every_undoable_kind_is_put_back_to_the_value_it_had_just_before`. The memory's own rules are
tested in `tests/usecases_actuation/test_undo.py`.

### A policy rule

Decide first which of four things you mean.

- **Something one house forbids or bounds:** no code. `never`, `clamps`, `routines`, `audited_scenes` and
  `colors` in policy.yaml (`docs/CONTRACTS.md` section 8, `examples/policy.yaml`).
- **Something NO house should allow:** a `NeverRule` in `BUILT_IN_NEVER`, or a domain in `NEVER_SERVICE_DOMAINS`, both
  in `src/haso_house/domain/policy.py`. The engine and `VoiceHa` share the resulting `NeverRules` object, so the rule
  is enforced twice with no further code. Test it in `tests/domain/test_never.py`.
- **What a client's scope covers** (areas or `all`, `domains`, `shared` pins, labels): ONE function, `covers` in
  `src/haso_house/domain/clients.py`. The engine, `reach` and the reads all ask it, so change it there and nowhere
  else; its table is in `tests/domain/test_policy_rules_and_clients.py`. A new field of a scope is parsed in
  `src/haso_house/keys/document.py` and enters `policy_hash` (below).
- **A new reason to raise a tier or to refuse:** `_settle` and `_judge` in `src/haso_house/policy/engine.py`, in the
  order the table of section 1 gives; keep the order, it is part of the security design. What ONE target is sent,
  and a number or a colour that keeps it from the key alone, is `plan_target` in `src/haso_house/policy/planning.py`. A pure helper belongs in
  `src/haso_house/policy/rules.py`; a new `VerdictRule` (`src/haso_house/domain/decisions.py`) names the rule in
  `policy_explain` and in the reach list, and gets a row in the table of rules in section 3. A new policy.yaml key
  is parsed in `src/haso_house/policy/document.py` into `PolicyDocument`.

**`policy_hash`** (`src/haso_house/policy/rules.py`; "the policy hash" of the other documents) is what a confirmation
is bound to: a SHA-256 over what the decision read and produced. After a confirmation the use case resolves and
decides again, and answers `policy_changed` when the entity ids or the hash differ (`_differs` in
`src/haso_house/usecases/actuation.py`). It guards against what CAN change while a challenge waits: a reload of
clients.yaml, and the registry (a label, an area, a device class). policy.yaml is read once, and the restart a
change of it needs drops every pending challenge.

- **In it:** the policy's `serial`, `limits` and `weather`; of the client its id, kind, scopes, area, `suspended`,
  both scopes, its own cap and its witness pin; of each resolved entity its id, reference, area, labels and device
  class; the tier; the calls.
- **Left out on purpose:** a client's rate limits, anchor and `announce_from`, which change nothing a request may
  do. `never`, `clamps`, `routines`, `audited_scenes`, `colors`, `soft_confirm`, `challenge_ttl_s` and `agent_scenes`
  count only through `serial` and through the tier and the calls they lead to; `location` and `spoken` count
  through `serial` alone, since no decision reads them.
- **When the material changes** (a key enters it, leaves it or is written in another shape): raise `_FORMAT`, say so
  in `CHANGELOG.md`, update the pinned pair of format number and digest in
  `test_the_hash_of_a_known_decision_is_pinned` and give a new key its row in `WHAT_A_DECISION_DEPENDS_ON`, both in
  `tests/policy_rules/test_rules.py`. Not every key a decision reads is in the material, as the two lists above say:
  a new key of clients.yaml that changes what a request may do enters it, a new key of policy.yaml counts through
  `serial` unless it is added as `limits` and `weather` were. The test pins the format number BESIDE the digest, so
  a digest that moved under an old number shows in review; raising it stays yours to remember.

Then run `tests/integration_core/test_key_alone_reach_golden.py`. If the golden list
`tests/integration_core/golden/key_alone_reach.txt` moves, read the diff line by line: that review is the acceptance
test of the tier model, and the change is a **contract** line. A rule may raise a tier; if yours lowers one, stop and
re-read `docs/ARCHITECTURE.md` section 12.

### A service, or a domain such as `switch`

The frozen table, `HouseService`, is the nineteen pairs ACTUATION can emit. It is not everything the server can
call: five more service calls are literals of the codec, `src/haso_house/ha/commands/requests.py`
(`calendar.get_events`, `weather.get_forecasts`, `todo.get_items`, which only read, and `todo.add_item` and
`todo.update_item`, which write to the lists household.yaml names). Each is a request type of its own, built by ONE
facade, with a test of its frame in `tests/ha_link/`. The five are pinned as a SET, read from the source of the
codec, by `test_beside_the_table_the_codec_writes_the_documented_service_calls_and_no_other` in
`tests/domain/test_services.py`: a sixth fails it, and is a contract change with a security review, as its
docstring says. "A household source" below has the rules for one.

The table has no `switch`, `fan` or `input_boolean` pair on purpose (a switch can drive anything), and
`policy-explain` answers `not_in_service_table` for one. To add one: a member of `HouseService` in
`src/haso_house/domain/services.py` with its data keys in `_WITH_DATA`, and its row in `_ROWS` of
`src/haso_house/service_table.py`. Only a new verb needs an `ActionKind`; one that takes a value also needs
`_PROBE_VALUES` in `src/haso_house/policy/reach.py`. The pinned tables in `tests/domain/` and `tests/policy_rules/`
fail until you list the service and choose its tier: WITNESS by default, `KEY_ALONE_SERVICES` in
`src/haso_house/domain/policy.py` otherwise. A new DOMAIN also joins `SCOPE_DOMAINS`, so clients.yaml begins to accept
it under `domains`: `tests/keys/test_parse_clients.py` and `docs/CONTRACTS.md` section 7 name `switch` as refused. No
test asks for these, so check by hand: its `_STATE_AFTER` row in `src/haso_house/testing/fake_house.py`, a row in
`src/haso_house/fast_path/intent_table.py`, and "nineteen" in `README.md` and `docs/CONTRACTS.md` section 8. Finish
with the golden reach review of "A policy rule" and a **contract** line in the changelog.

### A witness source

A new way for the SERVER to observe a person's consent (a Zigbee remote, a phone approval).

1. Implement the `WitnessSource` port (`src/haso_house/ports/actuation_path.py`) next to `EntityEdgeWitness` in
   `src/haso_house/witness.py`. That module is the only one a meta-test allows to construct `Evidence`.
2. A new `EvidenceKind` in `src/haso_house/domain/challenges.py`; it is a telemetry label, so add it to
   `docs/TELEMETRY.md` too.
3. Hand it to the `WitnessWatcher` in `src/haso_mcp/app/container.py`. The watcher and the ledger do not change: a
   source says only whether an event is GENUINE, never whether a challenge is waiting or still open.
4. Keep the three properties the tests in `tests/challenges_witness/` hold the existing source to: nothing a client
   sent is looked at, the origin is LOCAL, and the thing observed cannot be driven through this server (no service of
   the frozen table may target it).

### An operator diagnostic

Read-only by construction: the operator mount has no executor in its object graph. Keep it so.

1. If Home Assistant must be asked something new: a typed request in `src/haso_house/domain/ha_messages.py`, its
   frames and reply in `src/haso_house/ha/commands/`, a method on `DiagnosticsReader` (`src/haso_house/ports/ha.py`)
   implemented by `OperatorHa` in `src/haso_house/ha/facades.py`, and the same answer from the in-memory house
   (`src/haso_house/testing/fake_house.py`).
2. The use case in `src/haso_house/usecases/operator.py`. EVERY value leaves through
   `src/haso_house/usecases/redaction.py`: an attribute ALLOW-list, token-bearing fields masked, third-party text
   marked `untrusted`. Occupancy (`OCCUPANCY_DOMAINS` and `OCCUPANCY_PLATFORMS` in `src/haso_house/domain/queries.py`)
   is not served, and what people SAID (an audit record's `text`) only to a key with `operator:transcripts`.
3. Then the steps of "A tool", with `src/haso_mcp/operator_server.py` in place of the voice server.

### A household source

The household mount is deliberately small: `src/haso_house/household/` holds one module per source, each with ONE
port, ONE real adapter and nothing else (`calendar.py`: `CalendarSource`, `HaCalendarSource`; `notes.py`:
`NotesStore`, `MarkdownNotes`; `mail.py`: `Mailbox`, `ImapMailbox`, plus the acceptance rules `judge` and the
`MailIngest` service), and one fake per port in `testing.py`. `todo.py` is the exception that shows the smallest
case: its source IS Home Assistant, so `TodoService` sits straight on the facade `TodoHa`, and its double is the
in-memory house (`FakeHouse.todo_lists`), not a fake of its own.

1. **Another implementation of a source** (a calendar read straight from CalDAV, notes in a database): copy the
   source's module, implement its port, and register it HERE: `_wired` in `src/haso_mcp/app/household.py`, the one
   place that knows the concrete classes. Add its section to `HouseholdConfig` (`config.py`) and to
   `docs/CONTRACTS.md` section 12.
2. **Another tool:** the steps of "A tool", with `src/haso_mcp/household_server.py` as the server and a method on
   `AgendaService`, `NotesService` or `TodoService` that runs inside `HouseholdDesk.serve`. Keep the three rules the tests in
   `tests/household/` and `tests/e2e/test_household.py` hold the mount to: `detail` says `"untrusted": true`, a read
   that succeeds taints the session (with `reads_taint`, the default), a write is refused once tainted, by
   whatever tainted it.
3. **What Home Assistant is asked** goes through `HouseholdHa` (`src/haso_house/ha/facades.py`), which can emit ONE
   request, `GetCalendarEvents` (as `WeatherHa` can emit only `GetWeatherForecast`), or through `TodoHa`, which can
   emit three, on the to-do lists household.yaml names and nothing else. Fields are dropped where a reply is decoded
   (`src/haso_house/ha/commands/replies.py`, `todo.py` beside it), so a new field must be added there on purpose.
   A household WRITE to Home Assistant follows `TodoHa`: a request type that refuses every other domain, domain and
   service as literals of the codec, nothing of the target from the caller, and never the frozen service table.
4. No event may carry a title, a body, a query, an item, a list's name, an address, a subject or a file name: counts and enums only.
   `RecordingTelemetry` and `docs/TELEMETRY.md` section 3 hold you to the catalogue.

### A paragraph of `insights`

`haso-mcp insights` is one pure module, `src/haso_house/insights.py`: `summarise` turns audit records into the
`Insights` dataclass, `render_text` and `render_json` print it. To report something new, add a field to `Insights`,
fill it in `summarise`, give it a paragraph in `render_text` (`--json` follows by itself) and a row in
`docs/RUNBOOK.md` section 7; the tests are `tests/audit_log/test_insights.py`. It can only know what an audit record
holds: a new fact is first a field of `AuditRecord` (`src/haso_house/domain/audit.py`, `docs/CONTRACTS.md` section 9,
a **contract** line), as `duration_ms` was. The command (`_insights` in `src/haso_mcp/app/cli.py`) reads the files
with `read_audit_since` of `src/haso_house/audit.py`; it builds no container and never asks Home Assistant.

### A spoken form, a unit or a language

The words a model reads out beside a value (`docs/CONTRACTS.md` "Spoken forms") are chosen in ONE module per
language; the use cases only say WHICH field of a row a value is and hand it over.

1. **A unit** Home Assistant writes (`lx`, `kWh`): its row in `_UNITS` of `src/haso_house/domain/spoken_en_gb.py`,
   singular, plural and the decimals said; a unit of time goes in `_DURATION_UNITS` of `spoken_forms.py` instead.
   A unit no table knows is said not at all, never guessed. A row in the table of `tests/domain/test_spoken.py`.
2. **A field of a read** that should get words: the use case adds it to the words it hands `with_spoken`
   (`src/haso_house/usecases/reads.py`, `weather.py`, `src/haso_house/household/service.py`). Words are worded
   from what the SERVER typed (a number, a time it parsed), never from third-party text. The tool's description
   says to say them (`_SAY_SPOKEN` in `src/haso_mcp/descriptions.py`), and its `detail` in `docs/CONTRACTS.md`
   section 3 names the field.
3. **A language:** a module beside `spoken_en_gb.py` that implements `Wording` (`spoken.py`), a value of
   `SpokenLanguage`, its line in `WORDINGS`, and the table of `tests/domain/test_spoken.py` again, in its words.
   policy.yaml's `spoken.language` then accepts it (`docs/CONTRACTS.md` section 8).

## 3. Where to look when something breaks

Logs are JSON lines on standard error with `timestamp`, `level`, `event`, the bound context and the event's fields.
They never hold an entity id or anything a person said; those are in the audit trail (`audit.jsonl` in `data_dir`),
joined to the log by `request_id`. Under systemd:

```sh
alias hlog="journalctl -u haso-mcp -o cat | jq -cR 'fromjson?'"
# What went wrong lately.
hlog | jq -c 'select(.level == "error" or .level == "warning")'
# One call, stage by stage.
hlog | jq -c 'select(.request_id == "r-41")'
hlog | jq -c 'select(.event == "tool.call.finished" and .status != "ok") | {timestamp, client_id, tool, status, reason}'
hlog | jq -c 'select(.event == "policy.decision" and .client_id == "kitchen-node") | {tier, outcome, reason}'
# The same call in the audit trail: entities and words.
sudo jq -c 'select(.request_id == "r-41")' /var/lib/haso-mcp/audit.jsonl
```

| Symptom | Read first | Then |
|---|---|---|
| Names read as entity ids, or a light cannot be dimmed, just after Home Assistant restarted | `house.sync.finished` repeating for a minute or so | nothing to do: a name, a feature mask or a device class that arrives with an entity's first real state makes the mirror load again while it keeps serving (`_describes_anew` in `src/haso_house/house_model.py`) |
| Every tool answers `unavailable` | `ha.link.down`, `ha.link.auth_rejected`, `house.sync.failed`; gauges `haso_ha_link_up`, `haso_house_entities` (0 = unsynced) | `src/haso_house/ha/link.py`, `src/haso_house/house_model.py`. `/healthz` is liveness only and stays 200. `haso_house_syncs_total{result="superseded"}` climbing while `haso_ha_link_up` is 1 (and `house.sync.starved`) means the registries change faster than a load completes: look for an integration that spams registry updates. |
| Actuation answers `audit_unavailable` | `audit.write.failed` (`kind`, `error_type`) | `docs/RUNBOOK.md` section 3 |
| Start-up warns `ha.credential.admin` | its `is_admin`, `is_owner` | the token belongs to a Home Assistant administrator: make a dedicated non-admin user and a new token (`README.md`); only the operator tool `system_log` needs an administrator. The question is asked in `src/haso_house/ha/link.py` (`_report_credential`) |
| A node gets 401 or 403 | `auth.failed` (`failure`), `keys.load.failed`, `keys.expiring` | `docs/RUNBOOK.md` sections 2 and 4 |
| "It refused and I do not know why" | `policy.decision` (`reason`, `tier`); the DECISION audit record | `haso-mcp policy-explain --client ID --action JSON` shows the TRUE reason and the rule per entity: the table of rules below. The JSON is `{"action", "targets", "value"?, "unit"?}` and nothing else (an `act` call pasted with its `idempotency_key` is refused); a `run_routine` call cannot be put to it |
| It asks for the button (`needs_confirmation / witness_required`) where I expected it to act | the same two. This is a TIER, not a refusal: `policy-explain` exits 0 for it | `verdicts[].rule` in the answer of `policy-explain`, then the table of rules below. Every rule `key_alone_*` and the tier still `witness`: the request touches more entities than the key-alone cap |
| Calls are answered `refused / rate_limited` | `ratelimit.limited`; `detail.retry_after_s` in the answer | per client, `clients[].limits` in clients.yaml (`docs/CONTRACTS.md` section 7; NOT policy.yaml `limits`, which are the entity caps): raise `serial`, picked up within 5 seconds. HTTP 429 is something else: the gate's back-off for requests WITHOUT a valid key, which is no setting (`GateSettings` in `src/haso_mcp/gate.py`) |
| `undo` answers `nothing_to_undo` or `not_undoable` and I do not know why | `undo.remembered` (`outcome`, `entity_count`) of that `client_id`, most recent first: it is logged on the ACTION's request, not on the undo's | `remembered` and then nothing: five minutes passed, or the server restarted. `undone`: it was undone already (one level; the same key replays for 60 s). `unchanged`: every target was as asked already. `forgotten`: the caller hung up while its run went on. `not_undoable`: no row for that kind in `_READERS` (`src/haso_house/usecases/undo.py`), or a state the mirror could not read. `mixed_states`: the targets were in different states before. No line at all: nothing of that client ran (a dry run, a refusal, a failed run) |
| A sentence is not understood | `fast_path.planned` (`outcome`, `candidates`, `kept`, `retry`); `haso-mcp insights` counts the week's misses per sentence | a routine is named only WHOLE, by its id said as words or one of its `phrases` in policy.yaml (`routine_key` in `src/haso_house/domain/policy.py`: case, punctuation but `'` and spaces aside); `src/haso_house/fast_path/intent_table.py`; `retry: missed`: not in the singular either (`singular_sentence` in `src/haso_house/domain/entities.py`, English only); a client without an `anchor` misses area-less sentences by design, and so does one whose anchor the fast path ignores: `haso-mcp lint` warns `anchor ... is ignored` when the anchor stands in another area than the client's `area`, has no area, or has no device |
| The button press does nothing | `witness.evidence.rejected` (`verdict`), `challenge.expired`, `challenge.refused`, `tool.call.abandoned`; `select(.challenge_id == ...)` joins a press to its challenge | `docs/CONTRACTS.md` section 5: LOCAL origin, `off` for 2 s before the press (the debounce), a `delayed_off`, clocks on NTP. `tool.call.abandoned` on every retry: the node's per-request timeout is below the 40 s that section requires. `verdict: debounced`: a press within 2 s of the button's last release; it confirms nothing, and the held round says "Press once more." once. A button whose `delayed_off` is still running is `on`: pressing it again makes NO edge, so after that sentence the person has to wait until it has fallen back to `off` |
| Calls are slow | span tree `http.request` > `tool.call` > `executor.execute` > `executor.call` > `ha.request`; `haso_tool_call_duration_seconds`, `haso_ha_request_duration_seconds` | `ha.request.timed_out` names the request kind |
| Announcements do not arrive | No `announce.*` line at all: the helper is not listed, or its reference does not resolve (`haso-mcp lint`). `announce.dropped` says why a change queued nothing (`reason`: `duplicate` means the automation never cleared the helper; `baseline`, `house_not_synced`, `rate_limited` with `ratelimit.limited`, `outbox_full`, `store_failed`); then `announce.pulled` (`clients`), `outbox.queued`, `outbox.delivered`; `haso_announcements_pulled_total`, `haso_outbox_depth` | `AnnouncementPull` in `src/haso_house/usecases/announcements.py`, then `src/haso_house/outbox.py`; `docs/RUNBOOK.md` section 9 |
| An agent scene is not run, or not named, or a deleted one still is | `scenes.loaded` (`items`), `scenes.store.failed`; `fast_path.planned` with `outcome: scene`; the `decision` audit record of the run, by `scene_id` | a scene is SEEN only by a key that may read every light of it the house still has (`AgentScenes.visible` in `src/haso_house/usecases/agent_scenes.py`): another key's sentence goes to Home Assistant, its `run_scene` is `no_match`, its save of the name `name_taken` (`AgentScenes.replaceable`). A routine's name wins. A deletion from the command line lands within 5 s (`SCENES_RELOAD_S`); `docs/RUNBOOK.md` section 13 |
| `ha.voice.blocked` or `executor.forged_approval` | these should be impossible: the engine and the lowest layer disagree | treat as a security bug; do not "fix" it by relaxing the facade |
| Mail does not become notes | `household.mail.rejected` (`reason`), `household.mail.poll_failed` (`error_type` is the cause); `haso_household_mail_total` | `docs/RUNBOOK.md` section 6; the rules are `judge` in `src/haso_house/household/mail.py` |
| `agenda` answers `unavailable` while the house is up, or misses a calendar | `household.agenda.read` (`unresolved`); `tool.call.finished` with `house_unavailable` | a listed calendar names no entity any more (an integration set up again gets new unique ids): `haso-mcp lint`, then fix `calendar.calendars` |
| `notes_search`, `notes_read` or `notes_append` answers `unavailable` while the house is up | `tool.call.finished` with `tool` `notes_*` and `reason` `history_unavailable`; with mail on, `household.mail.poll_failed` with `error_type` `NotesError` as well | On these tools `history_unavailable` means the notes directory, not the recorder (`docs/CONTRACTS.md` section 3.3): `notes.directory` of household.yaml must exist, belong to the service's user and be writable, on a disk that is not full and answers within 5 s. The store is `src/haso_house/household/notes.py`; the tools log no cause of their own, and `insights` counts these calls in its `unavailable` column. A directory its group or others can WRITE is served, with the start-up warning `household.notes.shared_directory` (the mode is read in `src/haso_mcp/app/household.py`; `lint` says it too): `chmod go-w` it unless the share is meant. |
| House control refused after a calendar or notes question | `taint.raised` with cause `household_read` | by design: a household read ends actuation for that session (`docs/CONTRACTS.md` section 3.3), unless household.yaml says `reads_taint: false`. With that, a `tainted_session` after a household read has another cause: `taint.raised` names it (`claimed`: the node said its session read untrusted content, a web page, say) |
| Traces or metrics stop | `telemetry.export.failed` | telemetry fails open: the work itself is unaffected |

Set `HASO_MCP_LOG_FORMAT=console` and `HASO_MCP_LOG_LEVEL=debug` for a readable local run. `docs/TELEMETRY.md`
section 3 lists the events worth an alert.

**The rule `policy-explain` names** for each entity (`verdicts[].rule`; `VerdictRule` in
`src/haso_house/domain/decisions.py`, given by `_judge` and `_witness_rule` in `src/haso_house/policy/engine.py`),
and what an owner changes to get another answer. "Code" means no file does it: `KEY_ALONE_SERVICES` in
`src/haso_house/domain/policy.py` is not configurable.

| `rule` | The entity | What changes it |
|---|---|---|
| `key_alone_area`, `key_alone_shared`, `key_alone_routine` | is within the key's own reach | nothing to change. More entities than the cap still raise the REQUEST to `witness`: policy.yaml `limits.key_alone_max_entities`, or the client's `key_alone.max_entities` |
| `witness_scope` | is covered by the client's `witness_scope` only | clients.yaml: its area under `key_alone.areas`, or the entity under `key_alone.shared` |
| `witness_service` | is asked for a service a key never does alone: a cover, the vacuum, the climate MODE; or a routine that is not `key_alone` | a routine: `key_alone: true` under policy.yaml `routines`, after reading its script. A service: code. The owner's way round it is such a routine |
| `witness_label` | carries the label `haso_witness` | take the label off in Home Assistant (`examples/home-assistant/labels.md`) |
| `no_clamp` | would get a volume, a set-point or a light's colour temperature that no clamp bounds | policy.yaml `clamps` (`set_color_temp` for a light's white) |
| `witness_color` | would be sent a colour, and policy.yaml does not open colours to the key alone | policy.yaml `colors: {key_alone: true}`; a light whose colour must stay a button's: the label `haso_witness` |
| `out_of_scope` | is in neither scope of the client, which is answered as if the entity did not exist | clients.yaml: `key_alone` or `witness_scope` |
| `unaudited_scene` | is a scene the owner has not listed; refused as `out_of_scope` | policy.yaml `audited_scenes` |
| `undeclared_script` | is a routine's script that policy.yaml does not declare, or no script at all | policy.yaml `routines` |
| `never_rule` | is on the NEVER list; `rule_id` names the rule | a rule of policy.yaml `never`: that file. The label `critical_power`: take it off in Home Assistant. Any other built-in rule: code. A cover with no device class: `docs/RUNBOOK.md` section 5 |
| `not_in_service_table` | has no service for that action (a `switch`, a `fan`) | code: "A service, or a domain such as `switch`" in section 2 |

## 4. Running and debugging the tests

```sh
# Once: every tool below lands in .venv, none comes from your PATH.
uv sync --all-groups
# The five checks, exactly as CI runs them, stopping at the first red.
make check
uv run ruff check . && uv run ruff format --check . && uv run pyright
# The layer contracts of pyproject.toml.
uv run lint-imports
# All of tests/. CI adds --cov for the 90 % branch-coverage floor.
uv run pytest -q
# One directory. Which one a module has: docs/ARCHITECTURE.md section 3.
uv run pytest tests/policy_engine -q
# Repository rules: secrets, paths, layering, the telemetry catalogue.
uv run pytest tests/meta -q
```

`uv run X` and `.venv/bin/X` are the same program once the environment is synced. CI is
`.github/workflows/ci.yml`: a push to `main` and a pull request run the five checks once, on Python 3.12; both
supported Pythons run once a week and on request. `test_make_check_runs_exactly_what_ci_runs` in
`tests/release_docs/test_release_files.py` holds the `Makefile` to the workflow (the job is named `checks`, the
steps are five), and `tests/meta/test_walkthrough.py` counts the checks `docs/walkthrough.html` states: whoever
splits or reorders the checks changes those two tests, `AGENTS.md` section 2 and the README's "Development" with them.

- **Hermetic and socket-free.** No network, no real clock, no real house. Time is `FakeClock`: a test that waits calls
  `clock.advance(...)`, never sleeps. The house is `elm_cottage()` behind `FakeHaLink`; one double exists for EVERY
  port in `src/haso_house/testing/` (the household ports' three are in `src/haso_house/household/testing.py`; the
  table is `docs/ARCHITECTURE.md` section 13). Do not write a private fake: extend the shared one.
- **Markers, all skipped by default** (`tests/conftest.py`): `live` needs a socket or a real service (`--run-live`;
  today `tests/app/test_serve_live.py` and the WebSocket transport in `tests/ha_link/`), `requires_extra("module")`
  skips itself when that module of an optional extra is not installed (the OTLP exporter in `tests/telemetry/`).
- **Telemetry is asserted, not hoped for.** `RecordingTelemetry` is strict: an undeclared field, a value of the wrong
  type or the wrong instrument raises `TelemetryContractError` inside your test. The fix is usually the catalogue
  (`src/haso_house/ports/telemetry.py`, `telemetry_fields.py`, `telemetry_metrics.py`) plus `docs/TELEMETRY.md`;
  `tests/meta/test_telemetry_doc.py` keeps the two equal.
- **Tests that need a principal** go through the real ASGI app with `httpx2.ASGITransport`; the in-memory MCP client
  skips authentication. `tests/e2e/` does this for the whole server with the published TEST keys of
  `haso_house.testing`; `tests/integration_core/` wires the core without any protocol.
- **The whole real server, no socket.** `Overrides` (`src/haso_mcp/app/container.py`) swaps only the outside world for
  doubles: Home Assistant (or, with `transport`, the REAL link over a scripted socket), the clock, the stores, the
  keys. Three harnesses build the container that way, each for another question. What a CLIENT sees:
  `open_cottage()` of `tests/e2e/harness.py`. `Container.run`, start-up, SIGHUP and the ordered shutdown:
  `tests/app/harness.py` (its `Elm` is that rig, not the table of entity ids of `haso_house.testing`). The
  commands, in process: `CommandLine` of `tests/cli/conftest.py`. Start in `tests/app/` when a fault only shows
  once everything is wired.
- **Warnings are errors** (`filterwarnings = error`). An un-awaited coroutine or an unclosed file fails the run.
- **A test hangs:** something waits on real time or on a task nobody owns. Run it alone under
  `timeout 60 uv run pytest path::test -x`, and look for a wait that does not go through the injected `Clock`
  (`wait_at_most` in `src/haso_house/ports/clock.py`).
- **Two runs at once** collide on the coverage file: give each run its own `COVERAGE_FILE=$(mktemp)`.
- **The example and deployment files** (`examples/`, `deploy/`, this document's file names) are checked by
  `tests/release_docs/test_release_files.py`, which also runs `haso-mcp lint` over the two example files and holds
  `examples/home-assistant/` to a text helper the example clients list and to the operator mount's tools.

## 5. What is deliberately not built, and why

The roadmap is `docs/ARCHITECTURE.md` section 11. What a maintainer is most often tempted to add:

| Not built | Why |
|---|---|
| A demo mode: `haso-mcp serve` against the fictional house | Production code may not import the doubles (the import contract `test-doubles-stay-out-of-production`), so no flag can switch them in. To see it answer without a Home Assistant, run `tests/e2e/` (section 4). |
| A listener beyond loopback | Loopback only, by design: being local and in person is the security posture, not a stage (`docs/ARCHITECTURE.md` section 11). There is no TLS, and `bind_host` refuses anything but a literal loopback address. |
| More than one worker | Challenges, session taint and rate limits are in-process state; there is deliberately no `workers` setting. |
| Hot reload of policy.yaml | clients.yaml reloads because REVOCATION must take seconds. A policy change moves every pending confirmation's hash; v0.1 restarts instead. |
| A tool that edits keys, policy or the registry | The server must not be able to widen its own reach; operators are read-only. |
| A Home Assistant scene, script or automation written by a voice node; a voice or operator tool that deletes an agent scene | The owner's decision: a Home Assistant scene can set anything, which is why only reviewed ones run. An agent scene is a preset of this server's, run as `act` per light. Deleting one is the owner's, from the command line (`docs/RUNBOOK.md` section 13); the operator mount stays read-only. |
| Undo of more than the last action, of a routine or a scene, or of targets that were in different states | One level, one inverse action, five minutes, in memory. A history, or several inverse actions under one confirmation, would need a second actuation path; the answer is `not_undoable` instead. |
| A "raw service call" or "send this command" | The frozen `HouseService` table is what makes most of the NEVER list unrepresentable. A generic call would undo it. |
| Asking Home Assistant to HANDLE a sentence | That would execute with the server's credential and no policy. The fast path only recognises. |
| Speaker identity in a decision | A personalisation hint at most: no input of the policy engine has a field for it, and a test keeps it so. The hint itself is not carried yet: deferred, `docs/ARCHITECTURE.md` section 11. |
| A language model, audio, or a fetch tool | Not this server's job, and each would widen what a prompt injection can reach. |
| An `outputSchema` on a tool | SDK clients re-validate against it and would break on the first additive field. |
| Calendar writes, a trusted notes namespace, sending mail | The household mount reads third-party text into a language model's context. Anything it could WRITE or SEND on that model's say-so would be an injection's way out. The three exceptions write only in an untainted session: `notes_append` to one fixed file, `todo_add` and `todo_done` to the to-do lists household.yaml names. |
| Signed policy files, per-entity budgets and cooldowns, phone and Zigbee witnesses, notify on the household mount, a fleet arbiter | Deferred, not rejected: each has a place in the design (new `WitnessSource`s, new household sources) and none was needed to make v0.1 safe. |
