# Maintaining haso-mcp

This guide is for the person who opens this repository alone, perhaps in a year, to fix or add something. It tells
you where to look. It does not repeat the other documents. In a hurry? `AGENTS.md` is the one-page version:
commands, map and gates.

| Question | Document |
|---|---|
| I have twenty minutes and want the picture first | `docs/walkthrough.html`, which `tests/meta/test_walkthrough.py` holds to the code |
| Why is it shaped like this? What is the threat model? | `docs/ARCHITECTURE.md` |
| What may a client, an operator or a file rely on? | `docs/CONTRACTS.md` |
| What does every log event, span and metric mean? | `docs/TELEMETRY.md` |
| What are the coding rules CI enforces? | `docs/ENGINEERING.md` |
| Something happened in production: what do I do? | `docs/RUNBOOK.md` |

Three import packages live under `src/`:

- `haso_house` knows about a house. It imports neither the MCP SDK nor a web framework.
- `haso_mcp` is the MCP and HTTP adapter, plus the one composition root (the place that builds and connects every
  object).
- `haso_demo` is the `haso-mcp-demo` command. Nothing in the server imports it (the import contract
  `nothing-imports-the-demo`).

`docs/ARCHITECTURE.md` section 3 is the package map, with one line per module. Every package is imported from its
root (`from haso_house.domain import X`). So you may reorganise the inside of a package without touching its users.

## 1. How a request flows, stage by stage

This section follows one `act` call from a voice node, top to bottom. Each stage takes a typed value, logs one event
about what it decided and records one span. So the log of one `request_id` reads like this table. Why it is built
this way: `docs/ARCHITECTURE.md` section 5.

| Stage | Where | Hands on | Logs | Spans and metrics |
|---|---|---|---|---|
| Gate: body cap, proxy headers, `Host`, back-off. Every 401 and 403 about a key is classified once | `src/haso_mcp/gate.py`, `src/haso_mcp/auth_journal.py` | the request, untouched | `http.gate.refused`, `auth.failed`, `auth.backoff`. `http.request.rejected` for any other 4xx the app answers (a protocol refusal, an unknown path) | span `http.request`; `haso_http_requests_total`, `haso_gate_refusals_total`, `haso_auth_failures_total` |
| Key to principal; which tools this key may see; crash and denial reports | `src/haso_mcp/auth.py` (`StaticKeyVerifier`, `MountDoor`) | a `CallContext` whose client comes from the KEY. Binds `request_id`, `client_id`, `client_kind`, `tool` | `tool.call.denied`, `tool.call.crashed` | span `tool.call`; `haso_tool_denials_total` |
| Turn claims and arguments | `src/haso_mcp/voice_server.py`, `src/haso_mcp/arguments.py`, `src/haso_mcp/schemas.py` | an `ActRequest` and `TurnClaims` (unusable claims read as tainted) | none: a bad argument becomes an ordinary `refused / invalid_arguments` answer | - |
| Admission: suspension, scope, rate bucket, taint ledger. At the end, the TOOL_CALL audit record | `src/haso_house/usecases/admission.py`, `src/haso_house/taint.py`, `src/haso_house/ratelimit.py` | admitted, or a concluded refusal | `taint.raised`, `taint.claim.contradicted`, `ratelimit.limited`, and `tool.call.finished` for EVERY answered call. An abandoned call leaves `tool.call.abandoned` (`src/haso_mcp/auth.py`) | `haso_tool_calls_total`, `haso_tool_call_duration_seconds`, `haso_tool_refusals_total`, `haso_rate_limited_total` |
| The one actuation path | `src/haso_house/usecases/control.py`, `src/haso_house/usecases/actuation.py` | a `ProposedAction` and an `ActuationRef`. Binds `decision_id`, `challenge_id`. Writes the DECISION audit record BEFORE anything runs | `audit.write.failed` when it gave up on a write. `undo.remembered` after a run: what `undo` could now put back. `muting.remembered` after a run that sent a player that cannot mute a volume: what `unmute` now sets back | - |
| Resolve the selector on one snapshot; never truncates. A described request (a name, a room) means what the action can act on: `domains_of` in `src/haso_house/service_table.py` | `src/haso_house/house_model.py`, `src/haso_house/resolver.py` | every matching `Entity` | `resolver.resolved` (debug) | span `resolver.resolve`; `haso_resolver_duration_seconds` |
| Policy, in the order it runs: scope, then size; per target NEVER, clamp, service table, audited scenes and scripts, tier; then taint, and the confirmation owed. Scope comes before size, so a count cannot tell what lies beyond the scope | `src/haso_house/policy/engine.py`, `src/haso_house/policy/planning.py`, `src/haso_house/policy/rules.py`, `src/haso_house/service_table.py` | a `Decision`: `Approved` (the only way to an `ApprovedAction`), `NeedsConfirmation` or `Refused` | `policy.decision`, `policy.never.blocked`, `policy.clamped` | span `policy.evaluate`; `haso_policy_decisions_total`, `haso_never_blocks_total{layer="engine"}` |
| Confirmation, when owed: mint, long-poll, consume. Evidence comes from Home Assistant only | `src/haso_house/challenges.py`, `src/haso_house/witness.py`, `src/haso_mcp/confirmation.py` | an input-required round to the client, later a `ConfirmedChallenge` | `challenge.*`, `witness.evidence.*`, `confirmation.requested`, `confirmation.state.rejected` | span `challenge.wait`; no metric (when people confirm is not for `/metrics`) |
| Execute: seal check, idempotency, one call per entity, shielded. Timeouts: the facade's 10 s limit per call (so a slow hub's late answer is a success), the executor's 11 s as a backstop, 35 s for the worst run. An `unavailable` target is a failed call, and nothing is sent for it. Then the EXECUTION audit record | `src/haso_house/executor.py` | an `ExecutionReport` | `executor.finished`, `executor.call.failed`, `executor.idempotency.conflict`, `executor.forged_approval` | spans `executor.execute` > `executor.call`; `haso_executor_calls_total` |
| Last line of defence: its own NEVER and audited-target re-check, the frozen (domain, service) table | `src/haso_house/ha/facades.py` (`VoiceHa`), `src/haso_house/domain/services.py` | the one actuating request, `CallService` | `ha.voice.blocked` (should never fire) | `haso_never_blocks_total{layer="facade"}` |
| The one connection | `src/haso_house/ha/link.py`, `src/haso_house/ha/commands/` (the only Home Assistant command strings) | the typed reply | `ha.request.failed`, `ha.request.timed_out` | span `ha.request`; `haso_ha_requests_total` |
| Answer | `src/haso_mcp/envelope.py` | the `ToolEnvelope` as MCP structured content | - | - |

### The other entry points

The other entry points share the first four stages. After that they differ:

- **`handle_utterance`.** A sentence that names a routine of policy.yaml WHOLE becomes that routine's `run_routine`
  call, before admission. `FastPathService` in `src/haso_house/usecases/control.py` does this (`RoutineNames` in
  `src/haso_house/domain/routine_names.py`; `fast_path.planned` with `outcome: routine`). Any other sentence goes to
  `src/haso_house/fast_path/planner.py` and `intent_table.py`. They recognise it WITHOUT executing anything
  (`fast_path.planned`, span `fast_path.plan`). The plan then takes the actuation path above.
- **A call with `dry_run: true`** takes the same path. It stops in `_decide` of
  `src/haso_house/usecases/actuation.py`: after the DECISION record, before a challenge or the executor. It asks the
  taint ledger with `peek`, never `observe`, so a replay leaves the mirror as it was. `policy.decision` and
  `tool.call.finished` say `dry_run: true`. There is no `executor.*` line, and that is the proof.
- **A call SENT AGAIN after it was carried out** (same client, key and arguments, within 60 s, no confirmation
  state) stops right after admission. `_Call.answer` of `src/haso_house/usecases/actuation.py` asks
  `AnswerMemory.given` in `src/haso_house/usecases/answers.py`, which hands back the first answer. The log shows
  `tool.call.finished` with `replayed: true`, and nothing between it and the admission: no `policy.decision`, no
  `challenge.*`, no `executor.*`. The memory is filled in `_carry_out`, beside `UndoMemory`.
- **Agent scenes** exist only with `agent_scenes` in policy.yaml. They are wired in `src/haso_mcp/app/scenes.py`.
  - `save_scene` is `src/haso_house/usecases/scene_saving.py`. It asks every time, through the challenge ledger,
    and keeps the lights through `AgentScenes` (`scenes.saved`).
  - `run_scene`, and a sentence that names a scene the caller may see (`fast_path.planned` with `outcome: scene`),
    are `src/haso_house/usecases/agent_scenes.py`. It proposes a `SceneRun` (`act` per light) to the actuation
    path above.
  - `AgentScenes.run` reads the file (`src/haso_house/scene_store.py`) in the background (`scenes.loaded`,
    `scenes.store.failed`).
  - The commands are `src/haso_mcp/app/scene_commands.py`.
- **`undo`.** `ControlService.undo` in `src/haso_house/usecases/control.py` asks `UndoMemory`
  (`src/haso_house/usecases/undo.py`) what the caller's last action was. It proposes the inverse as an ordinary
  `EntityAction` and takes the actuation path above. Its records carry `undo_of`. After every run the memory logs
  what it made of it (`undo.remembered`). A later `undo` answers from that.
- **`find`, `query` and the context resources** are `src/haso_house/usecases/reads.py` (`reads.answered`, debug).
  - What `house://vocabulary` names, and in which order: `src/haso_house/usecases/vocabulary.py`. Its
    `Vocabulary.run`, a background service, counts what each client ran. A read never waits for it.
  - A row's `spoken` words come from `SpokenForms` (`src/haso_house/domain/spoken_forms.py`). `wire_spoken` in
    `src/haso_mcp/app/reads.py` hands them in, and the weather read and the agenda share them.
- **`weather` and `location`** are `src/haso_house/usecases/weather.py` and `src/haso_house/usecases/location.py`.
  Each has a read facade of its own (`WeatherHa`, `LocationHa`). Each is built only when policy.yaml has its key
  (`src/haso_mcp/app/weather.py`, `src/haso_mcp/app/location.py`). Neither looks at the taint ledger.
- **`node_hello` and the outbox** are `src/haso_house/usecases/announcements.py` and `src/haso_house/outbox.py`
  (`node.hello`, `outbox.*`). An announcement is no request. `AnnouncementPull`, a background service in that
  use-case module, queues the NEW text of a helper listed under `announce_from` for each lister
  (`announce.pulled`, `announce.dropped`).
- **The household mount** exists only with a household.yaml.
  - The server is `src/haso_mcp/household_server.py`, then `src/haso_house/household/service.py`. There
    `HouseholdDesk` admits, watches the session's taint and concludes every call (`household.*`).
  - A successful read taints the session in `src/haso_house/taint.py`, unless household.yaml says
    `reads_taint: false` (`HouseholdConfig` in `src/haso_house/household/config.py`).
  - The tools' descriptions follow that setting (`household_descriptions` in `src/haso_mcp/descriptions.py`).
- **The operator mount** is `src/haso_mcp/operator_server.py` and `src/haso_house/usecases/operator.py`.
  `src/haso_house/usecases/redaction.py` decides what may leave the server (`operator.read`).
- **In the background:** `src/haso_house/ha/link.py` (`ha.link.*`), `src/haso_house/house_model.py` (`house.sync.*`,
  `house.unsynced`), `src/haso_house/witness.py`, and the clients-file poll of `src/haso_house/keys/registry.py`
  (`keys.*`).

### Where it is wired

Everything is wired in ONE place, `src/haso_mcp/app/`:

- `src/haso_mcp/app/container.py` is the composition root. It builds the server, runs it and shuts it down.
- `src/haso_mcp/app/core.py` holds `SecurityCore`: the objects every decision and every call to the house goes
  through. They are built together because they share one approval seal, one NEVER list and one house model.
- `src/haso_mcp/app/startup.py` loads everything the server needs before it can start, and reports each failure.
- `src/haso_mcp/app/household.py` builds the household mount's sources.
- `src/haso_mcp/app/lint.py` holds the checks of `haso-mcp lint`; `src/haso_mcp/app/lint_reach.py` those of names
  that resolve and still open or protect less than they seem to.
- `src/haso_mcp/app/cli.py` is the `haso-mcp` command.
- `src/haso_mcp/app/init_command.py` is `haso-mcp init`. It wires a container on the drafts it wrote, so what it
  promises is what the server does.

`src/haso_mcp/asgi.py` stacks the gate, the mounts and the plain routes. Telemetry goes through the `Telemetry`
port (`src/haso_house/ports/telemetry.py`). The production side is `src/haso_house/telemetry/`. Nothing else
imports a logging, tracing or metrics library.

## 2. How to add the common things

This section has a recipe for each change that maintainers make most often.

One rule applies to all of them. A name a client, an operator or a dashboard can see is a contract: a tool, a
reason code, a config key, a log event, a metric. Write it into `docs/CONTRACTS.md` or `docs/TELEMETRY.md` FIRST.
Then give it a `CHANGELOG.md` line marked **contract**.

### A tool

Pick the sibling to copy first:

- **`find`** is the smallest complete example of a read over the caller's SCOPE. Follow `EntryPoint.FIND`,
  `FindRequest` and `parse_find` through the files below, and copy what you see.
- **`weather`** is the example of a tool that reads ONE entity the owner names in policy.yaml. (A house-wide entity
  has no area, and `areas: all` never covers one.) It has a use-case class and a facade of its own. It also takes
  what "A policy rule" says about a new policy.yaml key.
- **`act`**: copy it only for a tool that changes the house.

Then:

1. **The contract.** In `docs/CONTRACTS.md` section 3, add a `#### ` heading for the tool. Its FIRST `json` block
   is the input schema; `tests/mcp_plumbing/test_schemas.py` holds the code to it word for word. Then write the
   tier behaviour, the `detail` shape and the reasons.
2. **The count.** `docs/walkthrough.html` states the number of tools, and `tests/meta/test_walkthrough.py` counts
   them.
3. **The entry point.** In `src/haso_house/domain/calls.py`, add a member of `EntryPoint` and its row in `_SPECS`
   (mount, scope, rate bucket). `EntryPoint` is also the `tool` metric label, so telemetry needs nothing more.
4. **The request type.** Add a frozen dataclass in the fitting module of `src/haso_house/domain/`, exported from
   `src/haso_house/domain/__init__.py`. It refuses its own bad values with `InvalidValueError`.
5. **The driving port.** Add a method on a Protocol in `src/haso_house/ports/application.py`.
6. **The use case**, in `src/haso_house/usecases/`:
   - It fixes `ctx.tool` itself (`replace(ctx, tool=...)`), because admission and audit do not trust what the
     adapter wrote.
   - It starts with `CallGuard.admit` and ends with `CallGuard.conclude`.
   - It sees ports only.
   - A tool that CHANGES the house never grows a path of its own. It builds a `ProposedAction` and goes through
     `usecases/actuation.py`, so policy, confirmation, the executor and the audit records apply unchanged.
7. **The adapter.** Add the schema in `src/haso_mcp/schemas.py`, the description in `src/haso_mcp/descriptions.py`,
   a `parse_<tool>` in `src/haso_mcp/arguments.py`, and one row in `_routes` of `src/haso_mcp/voice_server.py`.
8. **The wiring.** A method added to an existing use-case class (`ReadService`, `ControlService`) needs no wiring.
   A NEW class is built by a function in a file of its own, as `wire_weather` in `src/haso_mcp/app/weather.py` is.
   `src/haso_mcp/app/container.py` only calls it, because that module is close to the 500-line cap.
9. **The tests.**
   - Add the parser and the documented call to `PARSERS` and `DOCUMENTED` of
     `tests/mcp_plumbing/documented_calls.py`. `CALLS` follows by itself.
   - The sweep in `tests/mcp_plumbing/test_arguments_sweep.py` then breaks the call in every way it knows, and holds
     your parser to the published schema.
   - Test the use case against the doubles of `haso_house.testing`.
   - Search `tests/` for the sibling's name. Each pinned list that names it needs yours too; `AGENTS.md` section 5
     lists them.
10. **By hand, since no test asks:** the module's line in `docs/ARCHITECTURE.md` section 3; the tool in `README.md`,
    with an UNVERIFIED bullet under its status heading; a section of `docs/RUNBOOK.md` if an operator has to set
    it up.

### An undoable action kind

What can be undone is ONE table: `_READERS` in `src/haso_house/usecases/undo.py`. Each action kind has a reader. The
reader writes the state an entity was in BEFORE the action as the action that leads back to it. A light that was off
reads as `turn_off`; a volume of 0.3 reads as `set_volume 30`.

1. To make another kind undoable, add its row. If no existing action kind can restore that state, the kind is not
   undoable and needs no row. A `mute` or `unmute` of a player that cannot mute is sent as a volume, so it is read
   by the second table, `_BY_VOLUME`, beside the first.
2. The prior state is read from the mirror's snapshot in `_carry_out` of `src/haso_house/usecases/actuation.py`, just
   before the executor runs. Nothing to add there.
3. Add a row for the new kind to `test_every_undoable_kind_is_put_back_to_the_value_it_had_just_before` in
   `tests/e2e/test_dry_run_and_undo.py`, where the scenarios are. The memory's own rules are tested in
   `tests/usecases_actuation/test_undo.py`.

Do not give undo a path of its own. The inverse goes through policy like any `act`. That is what keeps undo from
being a way round scope, NEVER, clamps, the witness tier and the taint rule.

### A policy rule

First decide which of four things you mean:

- **Something one house forbids or bounds.** No code: `never`, `clamps`, `routines`, `audited_scenes` and `colors`
  in policy.yaml (`docs/CONTRACTS.md` section 8, `examples/policy.yaml`).
- **Something NO house should allow.** Add a `NeverRule` to `BUILT_IN_NEVER` in
  `src/haso_house/domain/policy.py`. The engine and `VoiceHa` share the resulting `NeverRules` object, so the
  rule is enforced twice with no further code. Test it in `tests/domain/test_never.py`.
  `NEVER_SERVICE_DOMAINS`, in the same file, refuses no request: it keeps such a domain out of what an audited
  scene may `hold`, and the tests use it to keep the domain out of `HouseService`. Add the domain there as
  well, never instead.
- **What a client's scope covers** (areas or `all`, `domains`, `shared` pins, labels). This is ONE function: `covers`
  in `src/haso_house/domain/clients.py`. The engine, `reach` and the reads all ask it, so change it there and nowhere
  else. Its table of cases is in `tests/domain/test_policy_rules_and_clients.py`. A new field of a scope is parsed in
  `src/haso_house/keys/document.py` and enters `policy_hash` (below).
- **A new reason to raise a tier or to refuse.**
  - Change `_settle` and `_judge` in `src/haso_house/policy/engine.py`, in the order the table of section 1 gives.
    Keep that order: it is part of the security design.
  - What ONE target is sent, and a number or a colour that keeps it from the key alone, is `plan_target` in
    `src/haso_house/policy/planning.py`.
  - A pure helper belongs in `src/haso_house/policy/rules.py`.
  - A new `VerdictRule` (`src/haso_house/domain/decisions.py`) names the rule in `policy_explain` and in the reach
    list. It also gets a row in the table of rules in section 3.
  - A new policy.yaml key is a field in `src/haso_house/policy/sections.py`, or of `_PolicyFile` in
    `src/haso_house/policy/document.py`, which makes the `PolicyDocument`.

#### The policy hash

**`policy_hash`** (`src/haso_house/policy/rules.py`; "the policy hash" of the other documents) is what a confirmation
is bound to. It is a SHA-256 over what the decision read and produced. After a confirmation, the use case resolves
and decides again. It answers `policy_changed` when the entity ids or the hash differ (`_differs` in
`src/haso_house/usecases/actuation.py`).

The hash guards against what CAN change while a challenge waits: a reload of clients.yaml, and the registry (a label,
an area, a device class). policy.yaml is read once, and the restart that a change of it needs drops every pending
challenge.

- **In it:** the policy's `serial`, `limits` and `weather`. Of the client: its id, kind, scopes, area,
  `suspended`, both scopes, its own cap, its witness pin, its `confirm` and its `routines`. Of each resolved
  entity: its id, reference, area, labels and device class. The tier. The calls.
- **Left out on purpose:**
  - A client's rate limits, anchor and `announce_from`. They change nothing a request may do.
  - `never`, `clamps`, `routines`, `audited_scenes`, `colors`, `soft_confirm`, `challenge_ttl_s` and `agent_scenes`.
    They count only through `serial`, and through the tier and the calls they lead to.
  - A routine's `ask`, with the rest of `routines`. It decides whether a question is owed and what it says, as
    `soft_confirm` does, and changes no tier and no call. A pending confirmation never outlives its question:
    the restart that a new one needs drops every challenge, and `serial` moves with the edit.
  - `location` and `spoken`. They count through `serial` alone, since no decision reads them.

Not every key a decision reads is in the hashed material, as the lists above show. A new key of clients.yaml that
changes what a request may do enters it. A new key of policy.yaml counts through `serial`, unless it is added as
`limits` and `weather` were.

When the material changes (a key enters it, leaves it or is written in another shape):

1. Raise `_FORMAT`.
2. Say so in `CHANGELOG.md`.
3. Update the pinned pair of format number and digest in `test_the_hash_of_a_known_decision_is_pinned`, in
   `tests/policy_rules/test_rules.py`.
4. Give a new key its row in `WHAT_A_DECISION_DEPENDS_ON`, in the same file.

The test pins the format number BESIDE the digest, so a digest that moved under an old number shows in review.
Raising the number stays yours to remember.

#### Then the golden reach list

Run `tests/integration_core/test_key_alone_reach_golden.py`. If the golden list
`tests/integration_core/golden/key_alone_reach.txt` moves, read the diff line by line. That review is the acceptance
test of the tier model, and the change is a **contract** line. A rule may raise a tier. If yours lowers one, stop and
re-read `docs/ARCHITECTURE.md` section 12.

### A service, or a domain such as `switch`

The frozen table, `HouseService`, is the nineteen (domain, service) pairs that ACTUATION can emit.

It is not everything the server can call. Seven more service calls are written by the codec,
`src/haso_house/ha/commands/` (`requests.py` and the modules beside it):

- `calendar.get_events`, `weather.get_forecasts` and `todo.get_items`, which only read;
- `todo.add_item` and `todo.update_item`, which write to the lists household.yaml names;
- `notify.<name>`, the push to a phone household.yaml lists: the domain is a literal, the service the name
  household.yaml gives, which `PhoneHa` and `NotifyPhone` check;
- `script.turn_on` with two `variables`, which starts the ONE speech script household.yaml names.

Each of the seven is a request type of its own, built by ONE facade, with a test of its frame in `tests/ha_link/`.
They are pinned as a SET, read from the source of the codec, by
`test_beside_the_table_the_codec_writes_the_documented_service_calls_and_no_other` in `tests/domain/test_services.py`.
An eighth fails that test, and is a contract change with a security review, as its docstring says. "A household
source" below has the rules for one.

The table has no `switch`, `fan` or `input_boolean` pair, on purpose: a switch can drive anything. `policy-explain`
answers `not_in_service_table` for one. To add a service:

1. Add a member of `HouseService` in `src/haso_house/domain/services.py`, with its data keys in `_WITH_DATA`.
2. Add its row in `_ROWS` of `src/haso_house/service_table.py`.
3. Only a new verb needs an `ActionKind`. A verb that takes a value also needs `_PROBE_VALUES` in
   `src/haso_house/policy/reach.py`.
4. Choose its tier. WITNESS is the default; `KEY_ALONE_SERVICES` in `src/haso_house/domain/policy.py` otherwise. The
   pinned tables in `tests/domain/` and `tests/policy_rules/` fail until you list the service and choose its tier.
5. A new DOMAIN also joins `SCOPE_DOMAINS`, so clients.yaml begins to accept it under `domains`. Today
   `tests/keys/test_parse_clients.py` and `docs/CONTRACTS.md` section 7 name `switch` as refused.
6. Check by hand, since no test asks: its `_STATE_AFTER` row in `src/haso_house/testing/fake_house.py`; a row in
   `src/haso_house/fast_path/intent_table.py`; and every place that counts the table
   (`grep -rnw -e nineteen -e 19 README.md AGENTS.md docs`; `CHANGELOG.md` stays as history).
7. Finish with the golden reach review of "A policy rule", and a **contract** line in the changelog.

### A witness source

A witness source is a new way for the SERVER to observe a person's consent: a Zigbee remote, a phone approval.

1. Implement the `WitnessSource` port (`src/haso_house/ports/actuation_path.py`) next to `EntityEdgeWitness` in
   `src/haso_house/witness.py`. That module is the only one a meta-test allows to construct `Evidence`.
2. Add a new `EvidenceKind` in `src/haso_house/domain/challenges.py`. It is a telemetry label, so add it to
   `docs/TELEMETRY.md` too.
3. Hand it to the `WitnessWatcher` that `SecurityCore.build` makes in `src/haso_mcp/app/core.py`. The watcher and the
   ledger do not change. A source says only whether an event is GENUINE, never whether a challenge is waiting or
   still open.
4. Keep the three properties that the tests in `tests/challenges_witness/` hold the existing source to:
   - nothing a client sent is looked at;
   - the origin is LOCAL;
   - the thing observed cannot be driven through this server (no service of the frozen table may target it).

### An operator diagnostic

The operator mount is read-only by construction: it has no executor in its object graph. Keep it so.

1. **If Home Assistant must be asked something new:**
   - a typed request in `src/haso_house/domain/ha_messages.py`;
   - its frames and reply in `src/haso_house/ha/commands/`;
   - a method on `DiagnosticsReader` (`src/haso_house/ports/ha.py`), implemented by `OperatorHa` in
     `src/haso_house/ha/facades.py`;
   - the same answer from the in-memory house (`src/haso_house/testing/fake_house.py`).
2. **The use case** goes in `src/haso_house/usecases/operator.py`. EVERY value leaves through
   `src/haso_house/usecases/redaction.py`:
   - an attribute ALLOW-list;
   - token-bearing fields masked;
   - third-party text marked `untrusted`;
   - occupancy (`OCCUPANCY_DOMAINS` and `OCCUPANCY_PLATFORMS` in `src/haso_house/domain/queries.py`) not served,
     nor anything labelled `haso_private`;
   - what people SAID (an audit record's `text`) only to a key with `operator:transcripts`.
3. **Then the steps of "A tool"**, with `src/haso_mcp/operator_server.py` in place of the voice server.

### A household source

The household mount is deliberately small. `src/haso_house/household/` holds one module per source. Each has ONE
port, ONE real adapter and nothing else:

| Module | Port | Adapter |
|---|---|---|
| `calendar.py` | `CalendarSource` | `HaCalendarSource` |
| `notes.py` | `NotesStore` | `MarkdownNotes` |
| `mail.py` | `Mailbox` | `ImapMailbox`, plus the acceptance rules `judge` and the `MailIngest` service |

There is one fake per port, in `testing.py`. `todo.py`, `phones.py` and `speech.py` are the exceptions, and show
the smallest case. Their source IS Home Assistant, so `TodoService`, `PhoneService` and `SpeechService` sit
straight on the facades `TodoHa`, `PhoneHa` and `SpeechHa`. Their double is the in-memory house
(`FakeHouse.todo_lists`, `FakeHouse.phones`, `FakeHouse.script_runs`).

1. **Another implementation of a source** (a calendar read straight from CalDAV, notes in a database):
   - copy the source's module and implement its port;
   - register it in `_wired` in `src/haso_mcp/app/household.py`, the one place that knows the concrete classes;
   - add its section to `HouseholdConfig` (`config.py`) and to `docs/CONTRACTS.md` section 12.
2. **Another tool:** the steps of "A tool", with `src/haso_mcp/household_server.py` as the server, and a method on
   `AgendaService`, `NotesService`, `TodoService`, `PhoneService` or `SpeechService` that runs inside
   `HouseholdDesk.serve`. Keep the three rules that the tests in `tests/household/` and `tests/e2e/test_household.py`
   hold the mount to:
   - `detail` says `"untrusted": true`;
   - a read that succeeds taints the session (with `reads_taint`, the default);
   - a write is refused once the session is tainted, by whatever tainted it.
3. **What Home Assistant is asked** goes through one of four facades in `src/haso_house/ha/`:
   - `HouseholdHa` can emit ONE request, `GetCalendarEvents` (as `WeatherHa` can emit only `GetWeatherForecast`);
   - `TodoHa` can emit three, on the to-do lists household.yaml names and nothing else;
   - `PhoneHa` can emit ONE, `NotifyPhone`, to the notify actions household.yaml lists and nothing else;
   - `SpeechHa` (`speech.py`) can emit one, `StartSpeechScript`, for the ONE script and the rooms household.yaml
     names: no parameter can name another script, and the request refuses any entity but a script.

   Fields are dropped where a reply is decoded (`src/haso_house/ha/commands/replies.py`, `todo.py` beside it). So a
   new field must be added there on purpose. A household WRITE to Home Assistant follows `TodoHa`: a request type
   that refuses every other domain; domain and service as literals of the codec; nothing of the target from the
   caller; and never the frozen service table.
4. **Telemetry:** no event may carry a title, a body, a query, an item, a list's name, an address, a subject, a
   file name, a room or a sentence to say. Counts and enums only. `RecordingTelemetry` and `docs/TELEMETRY.md`
   section 3 hold you to the catalogue.

### A paragraph of `insights`

`haso-mcp insights` is one pure module, `src/haso_house/insights.py`. `summarise` turns audit records into the
`Insights` dataclass; `render_text` and `render_json` print it. To report something new:

1. Add a field to `Insights`.
2. Fill it in `summarise`.
3. Give it a paragraph in `render_text`. `--json` follows by itself.
4. Give it a row in `docs/RUNBOOK.md` section 7.
5. Test it in `tests/audit_log/test_insights.py`.

It can only know what an audit record holds. A new fact is first a field of `AuditRecord`
(`src/haso_house/domain/audit.py`, `docs/CONTRACTS.md` section 9, a **contract** line), as `duration_ms` was. The
command (`_insights` in `src/haso_mcp/app/cli.py`) reads the files with `read_audit_since` of
`src/haso_house/audit.py`. It builds no container and never asks Home Assistant.

### What `init` drafts

`haso-mcp init` is three modules: `src/haso_mcp/app/house_survey.py` judges the house,
`src/haso_mcp/app/draft_files.py` writes the text, `src/haso_mcp/app/init_command.py` reads, proves and reports. The
rules are in `docs/CONTRACTS.md` section 14.

1. **A reason to keep a light out, or to call something safe or not** goes into `house_survey.py`, with a row in
   `tests/cli/test_house_survey.py`. A name, a room's too, may only ever speak AGAINST a thing: whoever can rename
   it wrote it. Before `shown` lets the letters of one more alphabet through, look at them all: one that passes for a
   quotation mark ends the quotation.
2. **A key of the three files the drafts should know** goes into `draft_files.py`: a value through `_quoted`, a name
   through `shown` (or `called`) behind an id, a line that is off through `_switched_off`. Give the test house of
   `tests/cli/test_init_untrusted_text.py` a case of it: that file feeds every name and id with the worst text.
3. **Anything a draft switches ON** widens what a first key can do. `init` refuses drafts whose reach is not exactly
   the lights of the room; do not loosen that check, add to the comments.

### A spoken form, a unit or a language

Spoken forms are the words a model reads out beside a value (`docs/CONTRACTS.md` "Spoken forms"). They are chosen in
ONE module per language. The use cases only say WHICH field of a row a value is, and hand it over.

1. **A unit** Home Assistant writes (`lx`, `kWh`):
   - its row in `_UNITS` of `src/haso_house/domain/spoken_en_gb.py`: singular, plural and the decimals said;
   - a unit of time goes in `_DURATION_UNITS` of `spoken_forms.py` instead;
   - a row in the table of `tests/domain/test_spoken.py`.

   A unit no table knows is not said at all, never guessed.
2. **A field of a read** that should get words:
   - the use case adds it to the words it hands `with_spoken` (`src/haso_house/usecases/read_rows.py`, `weather.py`,
     `src/haso_house/household/service.py`);
   - the tool's description says to say them (`_SAY_SPOKEN` in `src/haso_mcp/descriptions.py`);
   - its `detail` in `docs/CONTRACTS.md` section 3 names the field.

   Words are built from what the SERVER typed (a number, a time it parsed), never from third-party text.
3. **A language:**
   - a module beside `spoken_en_gb.py` that implements `Wording` (`spoken.py`);
   - a value of `SpokenLanguage`, and its line in `WORDINGS`;
   - the table of `tests/domain/test_spoken.py` again, in its words.

   policy.yaml's `spoken.language` then accepts it (`docs/CONTRACTS.md` section 8).

## 3. Where to look when something breaks

This section maps a symptom to the log lines, metrics and code to read first.

Logs are JSON lines on standard error. Each has `timestamp`, `level`, `event`, the bound context and the event's
fields. Logs never hold an entity id or anything a person said. Those are in the audit trail (`audit.jsonl` in
`data_dir`), joined to the log by `request_id`. Under systemd:

```sh
alias hlog="journalctl -u haso-mcp -o cat | jq -cR 'fromjson?'"
# What went wrong lately.
hlog | jq -c 'select(.level == "error" or .level == "warning")'
# One call, stage by stage.
hlog | jq -c 'select(.request_id == "r-41")'
hlog | jq -c 'select(.event == "tool.call.finished" and .status != "ok") | {timestamp, client_id, tool, status, reason}'
hlog | jq -c 'select(.event == "policy.decision" and .client_id == "kitchen-node") | {tier, outcome, reason}'
# The same call in the audit trail: entities and words.
sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' | jq -cR 'fromjson? | select(.request_id == "r-41")'
```

For a readable local run, set `HASO_MCP_LOG_FORMAT=console` and `HASO_MCP_LOG_LEVEL=debug`. `docs/TELEMETRY.md`
section 3 lists the events worth an alert.

| Symptom | Read first | Then |
|---|---|---|
| Names read as entity ids, or a light cannot be dimmed, just after Home Assistant restarted | `house.sync.finished` repeating for a minute or so | Nothing to do. A name, a feature mask or a device class that arrives with an entity's first real state makes the mirror load again, while it keeps serving (`_describes_anew` in `src/haso_house/house_model.py`). |
| Every tool answers `unavailable` | `ha.link.down`, `ha.link.auth_rejected`, `house.sync.failed`; gauges `haso_ha_link_up`, `haso_house_entities` (0 = unsynced) | `src/haso_house/ha/link.py`, `src/haso_house/house_model.py`. `/healthz` is liveness only and stays 200. `haso_house_syncs_total{result="superseded"}` climbing while `haso_ha_link_up` is 1 (and `house.sync.starved`) means the registries change faster than a load completes: look for an integration that spams registry updates. |
| Actuation answers `audit_unavailable` | `audit.write.failed` (`kind`, `error_type`) | `docs/RUNBOOK.md` section 3 |
| Start-up warns `ha.credential.admin` | its `is_admin`, `is_owner` | The token belongs to a Home Assistant administrator. Make a dedicated non-admin user and a new token (`README.md`). Only the operator tool `system_log` needs an administrator. The question is asked in `src/haso_house/ha/link.py` (`_report_credential`). |
| A node gets 401 or 403 | `auth.failed` (`failure`), `keys.load.failed`, `keys.expiring`; `keys.kept_out` or `keys.kept_suspended`: the file gives back what an earlier one took away | `docs/RUNBOOK.md` sections 2 and 4 |
| One thing of the house is not found by any name | `unreadable` on `house.sync.finished` is above 0 | Home Assistant gave no readable `unique_id` for it, or a device that is not in its device list. It is left out whole, because its labels could not be known (`src/haso_house/ha/commands/registries.py`). `haso-mcp lint` names it |
| Every request gets 403 `proxied requests are refused`, or 421 | `http.gate.refused` with `rule` `proxy_header` or `host_mismatch` | A tunnel or a proxy leads straight to this server. Take it away and lead it to Home Assistant: a person's device reaches this server through a node, never directly (`docs/ARCHITECTURE.md` section 11). No setting lets it in. The log is the only trace: such a refusal is never in `audit.jsonl`. A `host_mismatch` alone can also be a local client that calls the server by a name outside `allowed_hosts`. |
| "It refused and I do not know why" | `policy.decision` (`reason`, `tier`); the DECISION audit record | `haso-mcp policy-explain --client ID --action JSON` shows the TRUE reason and the rule per entity: see the table of rules below. The JSON is `{"action", "targets", "value"?, "unit"?}` and nothing else (an `act` call pasted with its `idempotency_key` is refused). For a routine use `--utterance "<its name or a phrase>"`: it is explained as that routine's `run_routine`. |
| It asks for the button (`needs_confirmation / witness_required`) where I expected it to act | the same two. This is a TIER, not a refusal: `policy-explain` exits 0 for it | `verdicts[].rule` in the answer of `policy-explain`, then the table of rules below. If every rule is `key_alone_*` and the tier is still `witness`, the request touches more entities than the key-alone cap. |
| "Turn off the lights" is refused or not found in ONE room, while each lamp by its name works | `policy.decision` (`reason`, `entity_count`) | A light that stands there is on the NEVER list, labelled `haso_witness`, or out of scope (a group with a member elsewhere), and one of them refuses the whole request. `haso-mcp policy-explain --client ID --action '{"action": "turn_off", "targets": {"area": "kitchen"}}'` names it. Give it another area in Home Assistant, or see what changes its rule below. |
| `run_routine` answers `length_not_allowed`, or "for six hours" goes past the fast path | the DECISION audit record: `for_minutes`; the routine's `length` in policy.yaml; `policy-explain` with the sentence | Outside `min` and `max`, or the routine has no `length`: by design, and never bent to fit. A sentence that names no routine: `minutes_of` in `src/haso_house/domain/lengths.py` reads what it is certain of ("a few hours" is not a length), and the words around `{length}` have to be those of `length.phrases` |
| A routine asks a question first (`needs_confirmation / soft_confirmation_required`) even after the wake word | the routine's `ask` in policy.yaml; `policy.decision` (`tier`, `reason`) | By design: a routine with `ask` asks it before every run (`docs/CONTRACTS.md` section 8), and one that needs the button says it before the press. The rule is `_question` in `src/haso_house/policy/engine.py` and `confirmation_owed` in `src/haso_house/policy/checks.py`, the words `prompt_for` in `src/haso_house/policy/wording.py`. Take the line out, and restart, to run it without the question. |
| One client is asked first and the others are not, or its questions name the thing and the room | the client's `confirm` in clients.yaml; the DECISION audit record has `confirm` when that rule covers the request | By design (`docs/CONTRACTS.md` sections 5 and 7). Whether it asks is `Client.asks_first` in `src/haso_house/domain/clients.py`, read by `_settle`; the words are `what_to_do` in `src/haso_house/policy/questions.py`. |
| `run_routine` answers `unknown_routine` for a routine policy.yaml has, or a client is not offered `run_routine` | the DECISION audit record: `out_of_scope`, with the id in `routine`; `haso-mcp insights`; `routine_left_out` in `policy_explain` on the operator mount | The client's own `routines` in clients.yaml leaves it out (`Client.may_run` in `src/haso_house/domain/clients.py`), and the client is told what it would be told of a name nobody declared. A SENTENCE that names such a routine leaves no trace of it: it is a miss like any other. |
| Calls are answered `refused / rate_limited` | `ratelimit.limited`; `detail.retry_after_s` in the answer | The limits are per client: `clients[].limits` in clients.yaml (`docs/CONTRACTS.md` section 7). NOT policy.yaml `limits`, which are the entity caps. Raise `serial`; it is picked up within 5 seconds. HTTP 429 is something else: the gate's back-off for requests WITHOUT a valid key, which is no setting (`GateSettings` in `src/haso_mcp/gate.py`). |
| `undo` answers `nothing_to_undo` or `not_undoable` and I do not know why | `undo.remembered` (`outcome`, `entity_count`) of that `client_id`, most recent first. It is logged on the ACTION's request, not on the undo's | `remembered` and then nothing: five minutes passed, or the server restarted. `undone`: it was undone already (one level; the same key replays for 60 s). `unchanged`: every target was as asked already. `forgotten`: the caller hung up, and its run has not ended (a line follows when it does). `not_undoable`: no row for that kind in `_READERS` (`src/haso_house/usecases/undo.py`), or a state the mirror could not read, or the last thing was a household write or a saved scene. `mixed_states`: the targets were in different states before. No line at all: nothing of that client ran (a dry run, a refusal, a failed run), or its last action is still running. |
| `unmute` answers "I don't know what volume it was at", or names a player in `detail.volume_unknown` | `muting.remembered` (`outcome`, `entity_count`), most recent first, joined to the audit trail by `request_id` for the entity ids. It is logged on the request of the run that kept or forgot the volume | The player cannot mute, so its mute is a volume of 0 and its `unmute` sets back what this server kept (`docs/CONTRACTS.md`, `act`). `no_volume`: the mirror showed no volume when it was muted (a player in standby says none). `forgotten`: a `set_volume`, an `unmute` or an `undo` sent it another volume since. `dropped`: 64 others were muted since. No line at all since the mute: the server restarted, or never muted it. The memory is `MutedVolumes` in `src/haso_house/usecases/muting.py`. |
| A sentence is not understood | `fast_path.planned` (`outcome`, `candidates`, `kept`, `retry`); `haso-mcp insights` counts the week's misses per sentence | A routine is named only WHOLE: by its id said as words, or by one of its `phrases` in policy.yaml (`RoutineNames` in `src/haso_house/domain/routine_names.py`; case, punctuation but `'`, spaces, and polite words at the ends aside). Then `src/haso_house/fast_path/intent_table.py`. `retry: missed`: not recognised in the singular either (`singular_sentence` in `src/haso_house/domain/entities.py`, English only). A client without an `anchor` misses area-less sentences by design. So does one whose anchor the fast path ignores: `haso-mcp lint` warns `anchor ... is ignored` when the anchor stands in another area than the client's `area`, has no area, or has no device. |
| The button press does nothing | `witness.evidence.rejected` (`verdict`), `challenge.expired`, `challenge.refused`, `tool.call.abandoned`. `select(.challenge_id == ...)` joins a press to its challenge | `docs/CONTRACTS.md` section 5: LOCAL origin, `off` for 2 s before the press (the debounce), a `delayed_off`, clocks on NTP. `tool.call.abandoned` on every retry: the node's per-request timeout is below the 40 s that section requires. `verdict: debounced`: a press within 2 s of the button's last release. It confirms nothing, and the held round says "Press once more." once. A button whose `delayed_off` is still running is `on`, so pressing it again makes NO edge. After that sentence, the person has to wait until it has fallen back to `off`. |
| Calls are slow | span tree `http.request` > `tool.call` > `executor.execute` > `executor.call` > `ha.request`; `haso_tool_call_duration_seconds`, `haso_ha_request_duration_seconds` | `ha.request.timed_out` names the request kind |
| Announcements do not arrive | No `announce.*` line at all: the helper is not listed, or its reference does not resolve (`haso-mcp lint`). `announce.dropped` says why a change queued nothing (`reason`: `duplicate` means the automation never cleared the helper; `baseline`, `house_not_synced`, `rate_limited` with `ratelimit.limited`, `outbox_full`, `store_failed`). Then `announce.pulled` (`clients`), `outbox.queued`, `outbox.delivered`; `haso_announcements_pulled_total`, `haso_outbox_depth` | `AnnouncementPull` in `src/haso_house/usecases/announcements.py`, then `src/haso_house/outbox.py`; `docs/RUNBOOK.md` section 9 |
| An agent scene is not run, or not named, or a deleted one still is | `scenes.loaded` (`items`), `scenes.store.failed`; `fast_path.planned` with `outcome: scene`; the `decision` audit record of the run, by `scene_id` | A scene is SEEN only by a key that may read every light of it the house still has (`AgentScenes.visible` in `src/haso_house/usecases/agent_scenes.py`). For another key, its sentence goes to Home Assistant, its `run_scene` is `no_match`, and its save of the name is `name_taken` (`AgentScenes.replaceable`). A routine's name wins. A deletion from the command line lands within 5 s (`SCENES_RELOAD_S`); `docs/RUNBOOK.md` section 13. |
| `ha.voice.blocked` or `executor.forged_approval` | These should be impossible: the engine and the lowest layer disagree | Treat it as a security bug. Do not "fix" it by relaxing the facade. |
| Mail does not become notes | `household.mail.rejected` (`reason`), `household.mail.poll_failed` (`error_type` is the cause); `haso_household_mail_total` | `docs/RUNBOOK.md` section 6; the rules are `judge` in `src/haso_house/household/mail.py` |
| `agenda` answers `unavailable` while the house is up, or misses a calendar | `household.agenda.read` (`unresolved`); `tool.call.finished` with `house_unavailable` | A listed calendar names no entity any more (an integration set up again gets new unique ids). Run `haso-mcp lint`, then fix `calendar.calendars`. |
| `notes_search`, `notes_read` or `notes_append` answers `unavailable` while the house is up | `tool.call.finished` with `tool` `notes_*` and `reason` `history_unavailable`. With mail on, also `household.mail.poll_failed` with `error_type` `NotesError` | On these tools `history_unavailable` means the notes directory, not the recorder (`docs/CONTRACTS.md` section 3.3). `notes.directory` of household.yaml must exist, belong to the service's user and be writable, on a disk that is not full and answers within 5 s. The store is `src/haso_house/household/notes.py`. The tools log no cause of their own, and `insights` counts these calls in its `unavailable` column. A directory its group or others can WRITE is served, with the start-up warning `household.notes.shared_directory` (the mode is read in `src/haso_mcp/app/household.py`; `lint` says it too). `chmod go-w` it unless the share is meant. |
| House control refused after a calendar or notes question | `taint.raised` with cause `household_read` | By design: a household read ends actuation for that session (`docs/CONTRACTS.md` section 3.3), unless household.yaml says `reads_taint: false`. With that setting, a `tainted_session` after a household read has another cause, which `taint.raised` names (`claimed`: the node said its session read untrusted content, a web page, say). |
| Traces or metrics stop | `telemetry.export.failed` | Telemetry fails open: the work itself is unaffected. |

### The rule `policy-explain` names

For each entity, `policy-explain` names a rule (`verdicts[].rule`). The rules are `VerdictRule` in
`src/haso_house/domain/decisions.py`, given by `_judge` in `src/haso_house/policy/engine.py` and `witness_rule` in
`src/haso_house/policy/checks.py`.
This table says what an owner changes to get another answer. "Code" means no file does it: `KEY_ALONE_SERVICES` in
`src/haso_house/domain/policy.py` is not configurable.

| `rule` | The entity | What changes it |
|---|---|---|
| `key_alone_area`, `key_alone_shared`, `key_alone_routine` | is within the key's own reach | Nothing to change. More entities than the cap still raise the REQUEST to `witness`: policy.yaml `limits.key_alone_max_entities`, or the client's `key_alone.max_entities` |
| `witness_scope` | is covered by the client's `witness_scope` only | clients.yaml: its area under `key_alone.areas`, or the entity under `key_alone.shared` |
| `witness_service` | is asked for a service a key never does alone: a cover, the vacuum, the climate MODE; or a routine that is not `key_alone` | A routine: `key_alone: true` under policy.yaml `routines`, after reading its script. A service: code. The owner's way round it is such a routine |
| `witness_label` | carries the label `haso_witness`, or is an audited scene that sets such a thing | take the label off in Home Assistant (`examples/home-assistant/labels.md`) |
| `no_clamp` | would get a volume, a set-point or a light's colour temperature that no clamp bounds | policy.yaml `clamps` (`set_color_temp` for a light's white) |
| `witness_color` | would be sent a colour, and policy.yaml does not open colours to the key alone | policy.yaml `colors: {key_alone: true}`. For a light whose colour must stay a button's: the label `haso_witness` |
| `out_of_scope` | is in neither scope of the client, or is the script of a routine its own `routines` leaves out. This is answered as if the entity did not exist, and for such a script the trail says `no_match` too | clients.yaml: `key_alone` or `witness_scope`; for such a script, `routines` |
| `unaudited_scene` | is a scene the owner has not listed; refused as `out_of_scope` | policy.yaml `audited_scenes` |
| `scene_changed` | is an audited scene that now sets something its entry does not cover, or something that was left out of the house because it could not be read; refused as `out_of_scope`. `haso-mcp lint` names what | Home Assistant: take it out of the scene. Or policy.yaml `audited_scenes[].holds`, after reading the scene again |
| `undeclared_script` | is a routine's script that policy.yaml does not declare, or no script at all | policy.yaml `routines` |
| `never_rule` | is on the NEVER list; `rule_id` names the rule | A rule of policy.yaml `never`: that file. The label `critical_power`: take it off in Home Assistant. Any other built-in rule: code. A cover with no device class: `docs/RUNBOOK.md` section 5 |
| `not_in_service_table` | has no service for that action (a `switch`, a `fan`) | code: "A service, or a domain such as `switch`" in section 2 |
| `volume_unknown` | is a media player that cannot mute, asked to `unmute`, and the server remembers no volume of it: this server never muted it, read no volume when it did, set another volume since, dropped it as the oldest of 64, or restarted (`muting.remembered` says which: the table above). It is sent nothing and the other targets go ahead; with none left, the request is refused. `haso-mcp policy-explain` remembers none | Nothing in a file. `set_volume` says the volume; the next `mute` through this server remembers one again (`MutedVolumes` in `src/haso_house/usecases/muting.py`) |

## 4. Running and debugging the tests

This section says how to run the checks and what to do when a test misbehaves. The command table is in `AGENTS.md`
section 2.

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

`uv run X` and `.venv/bin/X` are the same program once the environment is synced.

### CI

CI is `.github/workflows/ci.yml`:

- `uv.lock` is committed. CI installs with `uv sync --locked --all-groups`, so every run uses the versions that were
  tested.
- A push to `main` and a pull request run the five checks once, on Python 3.12.
- Both supported Pythons run once a week, and on request.

`test_make_check_runs_exactly_what_ci_runs` in `tests/release_docs/test_release_files.py` holds the `Makefile` to the
workflow: the job is named `checks`, and the steps are five. `tests/meta/test_walkthrough.py` counts the checks that
`docs/walkthrough.html` states. Whoever splits or reorders the checks changes those two tests, and `AGENTS.md`
section 2 and the README's "Development" with them.

### What to know about the tests

- **Hermetic and socket-free.** No network, no real clock, no real house.
  - Time is `FakeClock`. A test that waits calls `clock.advance(...)`; it never sleeps.
  - The house is `elm_cottage()` behind `FakeHaLink`.
  - One double exists for EVERY port in `src/haso_house/testing/`. The household ports' three are in
    `src/haso_house/household/testing.py`. The table is `docs/ARCHITECTURE.md` section 13.
  - Do not write a private fake: extend the shared one.
- **Markers, all skipped by default** (`tests/conftest.py`):
  - `live` needs a socket or a real service (`--run-live`). Today: `tests/app/test_serve_live.py` and the WebSocket
    transport in `tests/ha_link/`.
  - `requires_extra("module")` skips itself when that module of an optional extra is not installed (the OTLP
    exporter in `tests/telemetry/`).
- **Telemetry is asserted, not hoped for.** `RecordingTelemetry` is strict. An undeclared field, a value of the wrong
  type or the wrong instrument raises `TelemetryContractError` inside your test. The fix is usually the catalogue
  (`src/haso_house/ports/telemetry.py`, `telemetry_fields.py`, `telemetry_metrics.py`) plus `docs/TELEMETRY.md`.
  `tests/meta/test_telemetry_doc.py` keeps the two equal.
- **Tests that need a principal** go through the real ASGI app with `httpx2.ASGITransport`. The in-memory MCP client
  skips authentication. `tests/e2e/` does this for the whole server, with the published TEST keys of
  `haso_house.testing`. `tests/integration_core/` wires the core without any protocol.
- **The whole real server, no socket.** `Overrides` (`src/haso_mcp/app/container.py`) swaps only the outside world
  for doubles: Home Assistant (or, with `transport`, the REAL link over a scripted socket), the clock, the stores,
  the keys. Three harnesses build the container that way, each for another question:
  - What a CLIENT sees: `open_cottage()` of `tests/e2e/harness.py`.
  - `Container.run`, start-up, SIGHUP and the ordered shutdown: `tests/app/harness.py`. Its `Elm` is that rig, not
    the table of entity ids of `haso_house.testing`.
  - The commands, in process: `CommandLine` of `tests/cli/conftest.py`.

  Start in `tests/app/` when a fault only shows once everything is wired.
- **The demo** (`haso-mcp-demo`, `src/haso_demo/`) is tested in `tests/demo/`.
- **Warnings are errors** (`filterwarnings = error`). An un-awaited coroutine or an unclosed file fails the run.
- **A test hangs.** Something waits on real time, or on a task nobody owns. Run it alone under
  `timeout 60 uv run pytest path::test -x`. Look for a wait that does not go through the injected `Clock`
  (`wait_at_most` in `src/haso_house/ports/clock.py`).
- **Two runs at once** collide on the coverage file. Give each run its own `COVERAGE_FILE=$(mktemp)`.
- **The example and deployment files** (`examples/`, `deploy/`, this document's file names) are checked by
  `tests/release_docs/test_release_files.py`. It also runs `haso-mcp lint` over the two example files. And it holds
  `examples/home-assistant/` to a text helper the example clients list, and to the operator mount's tools.

## 5. What is deliberately not built, and why

This section lists what a maintainer is most often tempted to add, and why it is absent. The roadmap is
`docs/ARCHITECTURE.md` section 11.

| Not built | Why |
|---|---|
| A demo mode: `haso-mcp serve` against the fictional house | Production code may not import the doubles (the import contract `test-doubles-stay-out-of-production`), so no flag can switch them in. The demo is a separate command instead: `haso-mcp-demo` (`src/haso_demo/`), which nothing in the server imports (`nothing-imports-the-demo`). `uv run haso-mcp-demo tour` shows the rules against Elm Cottage; `serve` serves that house on loopback. In tests, `tests/e2e/` drives the same server (section 4). |
| A listener beyond loopback, TLS, or a setting that trusts a proxy | A request may come from an authorised device of a named person, through a node on the server's own machine. The server itself listens on loopback only, has no TLS, and refuses a request that carries one of the three headers by which it knows a proxy or a tunnel. That is the security posture, not a stage (`docs/ARCHITECTURE.md` section 11): the way in from outside ends at Home Assistant, and a second one here would skip both the owner's door and the sign-in. `bind_host` refuses anything but a literal loopback address, and `tests/release_docs/test_posture.py` keeps these two sentences alike in every document that explains them, and the gate and the listener free of a switch. |
| A turn claim that says a turn came from a phone | The server would have to believe it. What tells a person's phone from a speaker is its key, so what a phone may do is written in ITS entry of clients.yaml. |
| More than one worker | Challenges, session taint and rate limits are in-process state. There is deliberately no `workers` setting. |
| Hot reload of policy.yaml | clients.yaml reloads because REVOCATION must take seconds. A policy change moves every pending confirmation's hash, so v0.1 restarts instead. |
| A tool that edits keys, policy or the registry | The server must not be able to widen its own reach. Operators are read-only. |
| A Home Assistant scene, script or automation written by a voice node; a voice or operator tool that deletes an agent scene | The owner decides. A Home Assistant scene can set anything, which is why only reviewed ones run. An agent scene is a preset of this server's, run as `act` per light. Deleting one is the owner's job, from the command line (`docs/RUNBOOK.md` section 13); the operator mount stays read-only. |
| Undo of more than the last action, of a routine or a scene, or of targets that were in different states | One level, one inverse action, five minutes, in memory. A history, or several inverse actions under one confirmation, would need a second actuation path. The answer is `not_undoable` instead. |
| A "raw service call" or "send this command" | The frozen `HouseService` table is what makes most of the NEVER list unrepresentable. A generic call would undo it. |
| Asking Home Assistant to HANDLE a sentence | That would execute with the server's credential and no policy. The fast path only recognises. |
| Speaker identity in a decision | A recording can imitate a voice, so a voice never widens anything. A node uses it to do LESS, by calling with a narrower key, and tells this server nothing. No input of the policy engine has a field for it, and a test keeps it so. As a personalisation hint it is not carried yet: deferred, `docs/ARCHITECTURE.md` section 11. |
| A language model, audio, or a fetch tool | Not this server's job, and each would widen what a prompt injection can reach. |
| An `outputSchema` on a tool | SDK clients re-validate against it, and would break on the first additive field. |
| Calendar writes, a trusted notes namespace, sending mail, a link a model wrote | The household mount reads third-party text into a language model's context. Anything it could WRITE or SEND on that model's say-so would be an injection's way out. The five exceptions act only in an untainted session: `notes_append` writes to one fixed file, `todo_add` and `todo_done` to the to-do lists household.yaml names, `send_to_phone` to the phones it lists, with no link but the directions the server writes, and `say_in_room` hands one line and a room household.yaml lists to the ONE speech script it names, which the owner wrote. |
| Signed policy files, per-entity budgets and cooldowns, phone and Zigbee witnesses, a fleet arbiter | Deferred, not rejected. Each has a place in the design (new `WitnessSource`s, new household sources), and none was needed to make v0.1 safe. |
