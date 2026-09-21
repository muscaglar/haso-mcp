# Maintaining haso-mcp

For the person who opens this repository alone, in a year, to fix or add something. It tells you where to
look; it does not repeat the other documents:

| Question | Document |
|---|---|
| Why is it shaped like this? What is the threat model? | `docs/ARCHITECTURE.md` |
| What may a client, an operator or a file rely on? | `docs/CONTRACTS.md` |
| What does every log event, span and metric mean? | `docs/TELEMETRY.md` |
| What are the coding rules CI enforces? | `docs/ENGINEERING.md` |
| Something happened in production: what do I do? | `docs/RUNBOOK.md` |

Two import packages live under `src/`: `haso_house` knows about a house and imports neither the MCP SDK nor
a web framework; `haso_mcp` is the MCP and HTTP adapter plus the one composition root. The package map with
one line per module is `docs/ARCHITECTURE.md` section 3. Every package is imported from its root
(`from haso_house.domain import X`), so you may reorganise the inside of one without touching its users.

## 1. How a request flows, stage by stage

An `act` call from a voice node, top to bottom. Each stage takes a typed value, logs one event about what
it decided and records one span, so the log of one `request_id` reads as this table. The reasoning behind
each stage is `docs/ARCHITECTURE.md` section 5.

| Stage | Where | Hands on | Logs | Spans and metrics |
|---|---|---|---|---|
| Gate: body cap, proxy headers, `Host`, back-off; every 401 and 403 classified once | `src/haso_mcp/gate.py`, `src/haso_mcp/auth_journal.py` | the request, untouched | `http.gate.refused`, `auth.failed`, `auth.backoff` | span `http.request`; `haso_http_requests_total`, `haso_gate_refusals_total`, `haso_auth_failures_total` |
| Key to principal; which tools this key may see; crash and denial reports | `src/haso_mcp/auth.py` (`StaticKeyVerifier`, `MountDoor`) | a `CallContext` whose client comes from the KEY; binds `request_id`, `client_id`, `client_kind`, `tool` | `tool.call.denied`, `tool.call.crashed` | span `tool.call`; `haso_tool_denials_total` |
| Turn claims and arguments | `src/haso_mcp/voice_server.py`, `src/haso_mcp/arguments.py`, `src/haso_mcp/schemas.py` | an `ActRequest` and `TurnClaims` (unusable claims read as tainted) | none: a bad argument becomes an ordinary `refused / invalid_arguments` answer | - |
| Admission: suspension, scope, rate bucket, taint ledger; at the end, the TOOL_CALL audit record | `src/haso_house/usecases/admission.py`, `src/haso_house/taint.py`, `src/haso_house/ratelimit.py` | admitted, or a concluded refusal | `taint.raised`, `taint.claim.contradicted`, `ratelimit.limited`, and `tool.call.finished` for EVERY call | `haso_tool_calls_total`, `haso_tool_call_duration_seconds`, `haso_tool_refusals_total`, `haso_rate_limited_total` |
| The one actuation path | `src/haso_house/usecases/control.py`, `src/haso_house/usecases/actuation.py` | a `ProposedAction` and an `ActuationRef`; binds `decision_id`, `challenge_id`; writes the DECISION audit record BEFORE anything runs | `audit.write.failed` when it gave up on a write | - |
| Resolve the selector on one snapshot; never truncates | `src/haso_house/house_model.py`, `src/haso_house/resolver.py` | every matching `Entity` | `resolver.resolved` (debug) | span `resolver.resolve`; `haso_resolver_duration_seconds` |
| Policy: size, scope, NEVER, service table, tier, taint, clamps, confirmation | `src/haso_house/policy/engine.py`, `src/haso_house/policy/rules.py`, `src/haso_house/service_table.py` | a `Decision`: `Approved` (the only way to an `ApprovedAction`), `NeedsConfirmation` or `Refused` | `policy.decision`, `policy.never.blocked`, `policy.clamped` | span `policy.evaluate`; `haso_policy_decisions_total`, `haso_never_blocks_total{layer="engine"}` |
| Confirmation, when owed: mint, long-poll, consume; evidence from Home Assistant only | `src/haso_house/challenges.py`, `src/haso_house/witness.py`, `src/haso_mcp/confirmation.py` | an input-required round to the client, later a `ConfirmedChallenge` | `challenge.*`, `witness.evidence.*`, `confirmation.requested`, `confirmation.state.rejected` | span `challenge.wait`; `haso_challenges_total`, `haso_witness_evidence_total` |
| Execute: seal check, idempotency, one call per entity (the facade's 4.5 s limit; the executor's 6 s is a backstop; 20 s for the worst run), shielded; the EXECUTION audit record | `src/haso_house/executor.py` | an `ExecutionReport` | `executor.finished`, `executor.call.failed`, `executor.idempotency.conflict`, `executor.forged_approval` | spans `executor.execute` > `executor.call`; `haso_executor_calls_total` |
| Last line of defence: own NEVER and audited-target re-check, the frozen (domain, service) table | `src/haso_house/ha/facades.py` (`VoiceHa`), `src/haso_house/domain/services.py` | the one actuating request, `CallService` | `ha.voice.blocked` (should never fire) | `haso_never_blocks_total{layer="facade"}` |
| The one connection | `src/haso_house/ha/link.py`, `src/haso_house/ha/commands/` (the only Home Assistant command strings) | the typed reply | `ha.request.failed`, `ha.request.timed_out` | span `ha.request`; `haso_ha_requests_total` |
| Answer | `src/haso_mcp/envelope.py` | the `ToolEnvelope` as MCP structured content | - | - |

The other entry points share the first four stages and then differ:

- `handle_utterance`: `src/haso_house/fast_path/planner.py` and `intent_table.py` recognise WITHOUT executing
  (`fast_path.planned`, span `fast_path.plan`); the plan then takes the actuation path above.
- `find`, `query`, the context resources: `src/haso_house/usecases/reads.py` (`reads.answered`, debug).
- `node_hello`, the outbox, `POST /hooks/announce`: `src/haso_mcp/routes.py`,
  `src/haso_house/usecases/announcements.py`, `src/haso_house/outbox.py` (`node.hello`, `hook.announce`,
  `outbox.*`).
- The operator mount: `src/haso_mcp/operator_server.py`, `src/haso_house/usecases/operator.py`, and
  `src/haso_house/usecases/redaction.py`, which decides what may leave the server (`operator.read`).
- In the background: `src/haso_house/ha/link.py` (`ha.link.*`), `src/haso_house/house_model.py`
  (`house.sync.*`, `house.unsynced`), `src/haso_house/witness.py`, and the clients-file poll of
  `src/haso_house/keys.py` (`keys.*`).

Everything is wired in ONE place, `src/haso_mcp/app/container.py`; `src/haso_mcp/asgi.py` stacks the gate, the
two mounts and the plain routes; `src/haso_mcp/app/cli.py` is the `haso-mcp` command. Telemetry goes through
the `Telemetry` port (`src/haso_house/ports/telemetry.py`); the production side is
`src/haso_house/telemetry/`, and nothing else imports a logging, tracing or metrics library.

## 2. How to add the common things

Whatever you add: a name a client, an operator or a dashboard can see (a tool, a reason code, a config key,
a log event, a metric) is a contract. Write it into `docs/CONTRACTS.md` or `docs/TELEMETRY.md` FIRST, and
give it a `CHANGELOG.md` line marked **contract**.

### A tool

1. `docs/CONTRACTS.md` section 3: input schema, tier behaviour, `detail` shape, reasons.
2. `src/haso_house/domain/calls.py`: a member of `EntryPoint` and its row in `_SPECS` (mount, scope, rate
   bucket). `EntryPoint` is also the `tool` metric label, so telemetry needs nothing more.
3. The request type: a frozen dataclass in the fitting module of `src/haso_house/domain/`, exported from
   `src/haso_house/domain/__init__.py`. It refuses its own bad values with `InvalidValueError`.
4. The driving port: a method on a Protocol in `src/haso_house/ports/application.py`.
5. The use case in `src/haso_house/usecases/`. It starts with `CallGuard.admit` and ends with
   `CallGuard.conclude`, and it sees ports only. A tool that CHANGES the house never grows a path of its
   own: build a `ProposedAction` and go through `usecases/actuation.py`, so that policy, confirmation, the
   executor and the audit records apply unchanged.
6. The adapter: the schema and description in `src/haso_mcp/schemas.py`, a `parse_<tool>` in
   `src/haso_mcp/arguments.py`, one row in `_routes` of `src/haso_mcp/voice_server.py`.
7. Hand the use case to the server in `src/haso_mcp/app/container.py`.
8. Tests: add the documented call to `tests/mcp_plumbing/documented_calls.py`; the sweep in
   `tests/mcp_plumbing/test_arguments_sweep.py` then breaks it in every way it knows and holds your parser
   to the published schema. Test the use case against the doubles of `haso_house.testing`.

### A policy rule

Decide first which of four things you mean.

- **Something one house forbids or bounds:** no code. `never`, `clamps`, `routines` and `audited_scenes` in
  policy.yaml (`docs/CONTRACTS.md` section 8, `examples/policy.yaml`).
- **Something NO house should allow:** a `NeverRule` in `BUILT_IN_NEVER`, or a domain in
  `NEVER_SERVICE_DOMAINS`, both in `src/haso_house/domain/policy.py`. The engine and `VoiceHa` share the
  resulting `NeverRules` object, so the rule is enforced twice with no further code. Test it in
  `tests/domain/test_never.py`.
- **What a client's scope covers** (areas or `all`, `domains`, `shared` pins, labels): ONE function, `covers` in
  `src/haso_house/domain/clients.py`. The engine, `reach` and the reads all ask it, so change it there and
  nowhere else; its table is in `tests/domain/test_policy_rules_and_clients.py`. A new field of a scope is
  parsed in `src/haso_house/keys.py` and MUST enter `policy_hash` too.
- **A new reason to raise a tier or to refuse:** the ordered steps in the docstring of
  `src/haso_house/policy/engine.py`; keep the order, it is part of the security design. A pure helper belongs
  in `src/haso_house/policy/rules.py`; a new `VerdictRule` (`src/haso_house/domain/decisions.py`) names the
  rule in `policy_explain` and in the reach list. A new policy.yaml key is parsed in
  `src/haso_house/policy/document.py` into `PolicyDocument` and MUST enter `policy_hash` (`rules.py`), or a
  pending confirmation would survive a change of it.

Then run `tests/integration_core/test_key_alone_reach_golden.py`. If the golden list
`tests/integration_core/golden/key_alone_reach.txt` moves, read the diff line by line: that review is the
acceptance test of the tier model, and the change is a **contract** line. A rule may raise a tier; if yours
lowers one, stop and re-read `docs/ARCHITECTURE.md` section 12.

### A witness source

A new way for the SERVER to observe a person's consent (a Zigbee remote, a phone approval).

1. Implement the `WitnessSource` port (`src/haso_house/ports/actuation_path.py`) next to `EntityEdgeWitness`
   in `src/haso_house/witness.py`. That module is the only one a meta-test allows to construct `Evidence`.
2. A new `EvidenceKind` in `src/haso_house/domain/challenges.py`; it is a telemetry label, so add it to
   `docs/TELEMETRY.md` too.
3. Hand it to the `WitnessWatcher` in `src/haso_mcp/app/container.py`. The watcher and the ledger do not change:
   a source says only whether an event is GENUINE, never whether a challenge is waiting or still open.
4. Keep the three properties the tests in `tests/challenges_witness/` hold the existing source to: nothing
   a client sent is looked at, the origin is LOCAL, and the thing observed cannot be driven through this
   server (no service of the frozen table may target it).

### An operator diagnostic

Read-only by construction: the operator mount has no executor in its object graph. Keep it so.

1. If Home Assistant must be asked something new: a typed request in
   `src/haso_house/domain/ha_messages.py`, its frames and reply in `src/haso_house/ha/commands/`, a method on
   `DiagnosticsReader` (`src/haso_house/ports/ha.py`) implemented by `OperatorHa` in
   `src/haso_house/ha/facades.py`, and the same answer from the in-memory house
   (`src/haso_house/testing/fake_house.py`).
2. The use case in `src/haso_house/usecases/operator.py`. EVERY value leaves through
   `src/haso_house/usecases/redaction.py`: an attribute ALLOW-list, token-bearing fields masked, third-party
   text marked `untrusted`. Occupancy (`OCCUPANCY_DOMAINS` and `OCCUPANCY_PLATFORMS` in
   `src/haso_house/domain/queries.py`) is not served.
3. Then the steps of "A tool", with `src/haso_mcp/operator_server.py` in place of the voice server.

## 3. Where to look when something breaks

Logs are JSON lines on standard error with `timestamp`, `level`, `event`, the bound context and the event's
fields. They never hold an entity id or anything a person said; those are in the audit trail
(`audit.jsonl` in `data_dir`), joined to the log by `request_id`. Under systemd:

```sh
alias hlog="journalctl -u haso-mcp -o cat | jq -cR 'fromjson?'"
hlog | jq -c 'select(.level == "error" or .level == "warning")'          # what went wrong lately
hlog | jq -c 'select(.request_id == "r-41")'                             # one call, stage by stage
hlog | jq -c 'select(.event == "tool.call.finished" and .status != "ok") | {timestamp, client_id, tool, status, reason}'
hlog | jq -c 'select(.event == "policy.decision" and .client_id == "kitchen-node") | {tier, outcome, reason}'
sudo jq -c 'select(.request_id == "r-41")' /var/lib/haso-mcp/audit.jsonl   # the same call: entities and words
```

| Symptom | Read first | Then |
|---|---|---|
| Every tool answers `unavailable` | `ha.link.down`, `ha.link.auth_rejected`, `house.sync.failed`; gauges `haso_ha_link_up`, `haso_house_entities` (0 = unsynced) | `src/haso_house/ha/link.py`, `src/haso_house/house_model.py`. `/healthz` is liveness only and stays 200. `haso_house_syncs_total{result="superseded"}` climbing while `haso_ha_link_up` is 1 (and `house.sync.starved`) means the registries change faster than a load completes: look for an integration that spams registry updates. |
| Actuation answers `audit_unavailable` | `audit.write.failed` (`kind`, `error_type`) | `docs/RUNBOOK.md` section 3 |
| A node gets 401 or 403 | `auth.failed` (`failure`), `keys.load.failed`, `keys.expiring` | `docs/RUNBOOK.md` sections 2 and 4 |
| "It refused and I do not know why" | `policy.decision` (`reason`, `tier`); the DECISION audit record | `haso-mcp policy-explain --client ID --action JSON` shows the TRUE reason and the rule per entity |
| A sentence is not understood | `fast_path.planned` (`outcome`, `candidates`, `kept`) | `src/haso_house/fast_path/intent_table.py`; a client without an `anchor` misses area-less sentences by design |
| The button press does nothing | `witness.evidence.rejected` (`verdict`), `challenge.expired`, `challenge.refused` | `docs/CONTRACTS.md` section 5: LOCAL origin, settled `off` for 10 s, a `delayed_off`, clocks on NTP |
| Calls are slow | span tree `http.request` > `tool.call` > `executor.execute` > `executor.call` > `ha.request`; `haso_tool_call_duration_seconds`, `haso_ha_request_duration_seconds` | `ha.request.timed_out` names the request kind |
| Announcements do not arrive | `hook.announce` (`status`, `reason`), `outbox.queued`, `outbox.delivered`, `outbox.store.failed`; `haso_outbox_depth` | `src/haso_house/outbox.py` |
| `ha.voice.blocked` or `executor.forged_approval` | these should be impossible: the engine and the lowest layer disagree | treat as a security bug; do not "fix" it by relaxing the facade |
| Traces or metrics stop | `telemetry.export.failed` | telemetry fails open: the work itself is unaffected |

Set `HASO_MCP_LOG_FORMAT=console` and `HASO_MCP_LOG_LEVEL=debug` for a readable local run. `docs/TELEMETRY.md`
section 3 lists the events worth an alert.

## 4. Running and debugging the tests

```sh
ruff check . && ruff format --check .
pyright
.venv/bin/lint-imports                     # the layer contracts of pyproject.toml
.venv/bin/pytest -q                        # all of tests/; CI adds --cov for the 90 % branch-coverage floor
.venv/bin/pytest tests/policy_engine -q    # one package's tests: directories mirror the modules
.venv/bin/pytest tests/meta -q             # repository rules: secrets, paths, layering, the telemetry catalogue
```

- **Hermetic and socket-free.** No network, no real clock, no real house. Time is `FakeClock`: a test that
  waits calls `clock.advance(...)`, never sleeps. The house is `elm_cottage()` behind `FakeHaLink`; one double
  exists for EVERY port in `src/haso_house/testing/` (the table is `docs/ARCHITECTURE.md` section 13). Do not
  write a private fake: extend the shared one.
- **Markers, all skipped by default** (`tests/conftest.py`): `live` needs a socket or a real service
  (`--run-live`; today `tests/app/test_serve_live.py` and the WebSocket transport in `tests/ha_link/`),
  `hardware` needs real hardware (`--run-hardware`; nothing uses it yet), `requires_extra("module")` skips
  itself when that module of an optional extra is not installed (the OTLP exporter in `tests/telemetry/`).
- **Telemetry is asserted, not hoped for.** `RecordingTelemetry` is strict: an undeclared field, a value of
  the wrong type or the wrong instrument raises `TelemetryContractError` inside your test. The fix is
  usually the catalogue (`src/haso_house/ports/telemetry.py`, `telemetry_fields.py`, `telemetry_metrics.py`)
  plus `docs/TELEMETRY.md`; `tests/meta/test_telemetry_doc.py` keeps the two equal.
- **Tests that need a principal** go through the real ASGI app with `httpx2.ASGITransport`; the in-memory
  MCP client skips authentication. `tests/e2e/` does this for the whole server with the published TEST keys
  of `haso_house.testing`; `tests/integration_core/` wires the core without any protocol.
- **The whole real server, no socket.** `Overrides` (`src/haso_mcp/app/container.py`) swaps only the outside
  world for doubles: Home Assistant, the clock, the stores, the key source. `tests/app/harness.py` builds the
  container that way; start-up, SIGHUP and the ordered shutdown are tested in `tests/app/`. Start there when
  a fault only shows once everything is wired.
- **Warnings are errors** (`filterwarnings = error`). An un-awaited coroutine or an unclosed file fails the run.
- **A test hangs:** something waits on real time or on a task nobody owns. Run it alone under
  `timeout 60 .venv/bin/pytest path::test -x`, and look for a wait that does not go through the injected
  `Clock` (`wait_at_most` in `src/haso_house/ports/clock.py`).
- **Two runs at once** collide on the coverage file: give each its own, `COVERAGE_FILE=$(mktemp) .venv/bin/pytest ...`.
- **The example and deployment files** (`examples/`, `deploy/`, this document's file names) are checked by
  `tests/release_docs/test_release_files.py`, which also runs `haso-mcp lint` over the two example files.

## 5. What is deliberately not built, and why

The roadmap is `docs/ARCHITECTURE.md` section 11. What a maintainer is most often tempted to add:

| Not built | Why |
|---|---|
| A listener beyond loopback | v0.1 has no TLS. `bind_host` refuses anything but a literal loopback address until a private CA and a LAN listener arrive together. |
| More than one worker | Challenges, session taint and rate limits are in-process state; there is deliberately no `workers` setting. |
| Hot reload of policy.yaml | clients.yaml reloads because REVOCATION must take seconds. A policy change moves every pending confirmation's hash; v0.1 restarts instead. |
| A tool that edits keys, policy or the registry | The server must not be able to widen its own reach; operators are read-only. |
| A "raw service call" or "send this command" | The frozen `HouseService` table is what makes most of the NEVER list unrepresentable. A generic call would undo it. |
| Asking Home Assistant to HANDLE a sentence | That would execute with the server's credential and no policy. The fast path only recognises. |
| Speaker identity in a decision | A personalisation hint at most: no input of the policy engine has a field for it, and a test keeps it so. |
| A language model, audio, or a fetch tool | Not this server's job, and each would widen what a prompt injection can reach. |
| An `outputSchema` on a tool | SDK clients re-validate against it and would break on the first additive field. |
| Signed policy files, per-entity budgets and cooldowns, phone and Zigbee witnesses, the household mount, a fleet arbiter | Deferred, not rejected: each has a place in the design (new `WitnessSource`s, a `HouseholdHa` facade) and none was needed to make v0.1 safe. |
