# Architecture

This document explains how haso-mcp is put together and why. `docs/CONTRACTS.md` fixes what clients see,
`docs/TELEMETRY.md` fixes what operators see, `docs/ENGINEERING.md` is the coding standard. Examples use a
fictional house, Elm Cottage (hallway, kitchen, lounge, study, bedroom).

## 1. Purpose

haso-mcp is a policy-enforcing Model Context Protocol server in front of Home Assistant. A client (a voice
node in a room, a diagnostic tool on a laptop, an automation) gets its own revocable API key with scopes.
The server alone holds the Home Assistant credential, decides server-side what each key may do to which
entity, asks for confirmation it can verify itself when an action is wide or irreversible, refuses a
hard-coded NEVER list for everyone, and writes down who asked for what.

It is not a voice assistant, holds no language model and no audio. It assumes its clients can be wrong
(a prompt-injected model) or hostile (a stolen key), and bounds the harm either can do.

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

One line per module. `(wp: id)` names the work package that owns it; modules without one are frozen
contracts.

```
src/haso_house/
  domain/                 frozen dataclasses, enums, NewTypes; no I/O, no clock
    ids.py                identifier NewTypes; parse_entity_id
    json_types.py         JsonValue, JsonObject, frozen_object
    errors.py             HasoError and the errors the domain itself raises
    scopes.py  tiers.py   Scope; Tier, the 6 and 12 entity limits
    entities.py snapshot.py   EntityRef (domain + platform + unique_id), Entity, Area, EntityState; HouseSnapshot
    clients.py            Client, scopes of reach, the rules a witness pin must meet
    client_keys.py        key_hash, stored credentials, the clients document, KeyCheck
    actions.py            ActionKind, TargetSelector (ALL_AREAS), ActRequest, RoutineRequest, UtteranceRequest
    services.py           HouseService: THE frozen table of (domain, service); SERVICE_DATA; ServiceCall
    never.py              NeverRule, the built-in NEVER list, NEVER_SERVICE_DOMAINS
    policy_rules.py       PolicyDocument, clamps, routines, KEY_ALONE_SERVICES, AuditedTargets
    decisions.py          ProposedAction (EntityAction | RoutineRun), Decision, explanations, ReachEntry
    approved.py           ApprovedAction, ActuationRef, ApprovalSeal, ApprovalMinter: only a policy engine can mint
    execution.py          CallStatus, EntityOutcome, ExecutionReport
    challenges.py evidence.py confirmation.py   challenges, ConfirmedChallenge, server-observed evidence, rounds
    turn.py context.py    TurnClaims (the _meta turn claims), CallContext
    envelope.py reasons.py phrases.py   ToolEnvelope, reason codes, server-authored wording
    entry_points.py resources.py   EntryPoint/EntryPointSpec catalogue, MOUNT_CLIENT_KINDS; resource URIs
    resolution.py readings.py recognition.py diagnostics.py   find/resolve, query, fast path, operator types
    outbox.py node.py audit.py   announcements, node_hello, audit records and AuditEvent
    ha_requests.py house_events.py   the typed requests and events of the one HA connection
  ports/                  small typing.Protocols, errors next to the port that raises them
    clock.py ids.py telemetry.py telemetry_events.py telemetry_fields.py telemetry_metrics.py telemetry_labels.py
    ha_link.py            HaLink: the ONE connection; every request carries its caller's time limit
    ha_roles.py           ServiceCaller, SentenceRecogniser, RecorderReader, DiagnosticsReader, WitnessFeed
    stores.py witness.py  AuditSink, OutboxStore, KeySource, OutboxCue; WitnessSource
    actuation_path.py     HouseView, TargetLookup, PolicyDecider, PolicyExplainer, ActionRunner, UtterancePlanner
    challenges.py         ChallengeLedger (for use cases), EvidenceInbox (for the witness watcher)
    client_state.py       ClientDirectory, TaintLedger, RateLimiter
    announcements.py      AnnouncementQueue
    admission.py          CallGuard: admit, charge, conclude
    application.py        driving ports: one method per tool, called by the adapter
  clock.py                SystemClock; wait_at_most (every timeout in the code base)
  identifiers.py          RandomIdSource: unguessable ids from the system CSPRNG
  testing/                a double for EVERY port, the fictional house "Elm Cottage", builders (section 13)
  telemetry/              logging.py tracing.py metrics.py facade.py            (wp: telemetry)
  ha/commands.py          the ONLY module with Home Assistant command strings     (wp: ha-link)
  ha/transport.py         WsTransport protocol + websockets implementation        (wp: ha-link)
  ha/link.py              auth (standalone | supervisor), correlation, reconnect  (wp: ha-link)
  ha/testing/fake_ha.py   scripted frame-level transport                          (wp: ha-link)
  ha/voice_ha.py          VoiceHa: actuation + voice reads, own re-checks         (wp: ha-facades)
  ha/operator_ha.py       OperatorHa: read-only diagnostics                       (wp: ha-facades)
  ha/witness_ha.py        WitnessHa: state changes with origin                    (wp: ha-facades)
  executor.py             ApprovedAction -> per-entity calls, 5 s, shielded, audited (wp: executor)
  house_model.py          registry mirror, resync, no snapshot before first sync  (wp: house-model-resolver)
  resolver.py             TargetResolver: never truncates silently                (wp: house-model-resolver)
  service_table.py        ActionKind x domain -> HouseService + data (pure)       (wp: policy-rules)
  policy/blast_radius.py transforms.py hashing.py   tier by count, clamps, policy hash (wp: policy-rules)
  policy/engine.py        the gate: tiers, decisions, the only minter             (wp: policy-engine)
  policy/document.py reach.py   policy.yaml parser; key-alone reach generator     (wp: policy-document-reach)
  fast_path/recogniser.py intent_table.py planner.py                              (wp: fast-path)
  challenges.py witness.py  ChallengeBook; WitnessWatcher, EntityEdgeWitness      (wp: challenges-witness)
  taint.py ratelimit.py   SessionTaint mirror; token buckets                      (wp: admission-limits)
  usecases/admission.py   the CallGuard: admit, charge and conclude               (wp: admission-limits)
  audit.py                JSONL audit log with rotation                           (wp: audit-log)
  outbox.py               Outbox + JSONL store                                    (wp: outbox)
  keys.py                 KeyRegistry, clients.yaml parser, keygen                (wp: keys)
  usecases/control.py fast_path.py actuation.py                                   (wp: usecases-actuation)
  usecases/reads.py hello.py announcements.py                                     (wp: usecases-reads-node)
  usecases/operator.py redaction.py                                               (wp: usecases-operator)
src/haso_mcp/
  envelope.py             ToolEnvelope <-> MCP structured content                 (wp: mcp-plumbing)
  schemas.py              every tool's published JSON input schema                (wp: mcp-plumbing)
  arguments.py            raw arguments -> domain requests, validated by US       (wp: mcp-plumbing)
  auth.py                 StaticKeyVerifier over ClientDirectory; tool visibility (wp: mcp-plumbing)
  confirmation.py         confirmation rounds <-> InputRequiredResult; state codec (wp: mcp-plumbing)
  voice_server.py         the server for /voice/mcp                               (wp: mcp-servers)
  operator_server.py      the server for /operator/mcp, a SEPARATE object         (wp: mcp-servers)
  gate.py                 PreAuthGate: pure ASGI, ahead of all SDK parsing        (wp: http-gate)
  auth_journal.py         every 401 and 403: classified, logged, audited, once    (wp: http-gate)
  routes.py               /healthz, /metrics, /hooks/announce                     (wp: routes-config)
  config/models.py loader.py   settings for standalone | supervisor               (wp: routes-config)
  asgi.py                 Starlette composition: gate, mounts, lifespan           (wp: composition)
  app/container.py        the composition root                                    (wp: composition)
  app/cli.py              serve, keygen, policy-explain, reach, lint              (wp: cli)
tests/fixtures/           elm_clients.yaml, elm_policy.yaml: the documented example files, frozen
tests/integration_core/   the real engine, resolver, facades, executor, ledger together (wp: core-smoke)
tests/e2e/                the real ASGI app, real keys, Elm Cottage               (wp: e2e)
```

## 4. Layers

Imports point inwards. `import-linter` enforces this from `pyproject.toml`; modules on one line are
siblings and may not import each other.

```
   haso_mcp.app                     the only place that knows every concrete class
        |
   haso_mcp.asgi
        |
   voice_server | operator_server | routes
        |
   confirmation | auth | gate | auth_journal
        |
   envelope | schemas | arguments | config                                  haso_mcp
  ------+---------------------------------------------------------------------------
   haso_house.usecases              depend on PORTS only, never on a core module  haso_house
        |
   ha | policy | fast_path | telemetry | house_model | resolver | executor |
   challenges | witness | taint | outbox | ratelimit | audit | keys
        |
   service_table
        |
   clock | identifiers     (testing sits here too, and nothing in production may import it)
        |
   ports
        |
   domain
```

Three further contracts make the layering useful rather than decorative:

- **Use cases see ports only.** `haso_house.usecases` may not import `haso_house.ha`, `policy`, `executor`
  or any other concrete core module. The composition root hands each use case the role it needs. A voice
  use case therefore cannot import `operator_ha` or `witness_ha`, because it cannot import any of them.
- **The adapter sees ports only.** Outside `haso_mcp.app`, `haso_mcp` imports `haso_house.domain` and
  `haso_house.ports` and nothing else.
- **Vendor libraries stay in their adapter.** `websockets` only in `haso_house.ha`; structlog,
  OpenTelemetry and Prometheus only in `haso_house.telemetry`; `mcp` and `starlette` only in `haso_mcp`.

Rules imports cannot express are AST meta-tests in `tests/meta/test_architecture_rules.py`: Home Assistant
command strings only in `haso_house.ha.commands` (and the scripted transport that plays Home Assistant's
part in tests); `.call_service(` called only from `haso_house.executor` and `haso_house.ha`; the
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
3. **Visibility.** Both servers are built on the SDK's low-level `Server`, whose `tools/list` and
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
   raise it.
6. **Resolve.** One `HouseView.snapshot()` is taken (or the answer is `unavailable / house_not_synced`).
   `TargetLookup.resolve` turns the selector into EVERY matching entity. It never truncates. An absent area
   means the caller's own room, from its key and never from an argument; `"*"` means the whole house.
7. **Policy tier.** The use case builds a `ProposedAction` (what policy may look at) and an `ActuationRef`
   (request id, idempotency key, argument digest: what an approval carries and no decision reads), and
   calls `PolicyDecider.evaluate`. On resolved ids the engine applies, in order: the size limit (more than
   12 is refused), the client's scopes, the NEVER list, the frozen service table, the blast-radius tier
   (7 to 12 entities is WITNESS), labels and services that always need a witness, a missing clamp (WITNESS),
   the taint rule, the clamps, and the soft-confirmation triggers. Size and scope come first so that a
   refusal can never name, or count, something the caller could not already see. The decision is audited
   BEFORE anything runs; if the audit trail cannot be written, the answer is
   `unavailable / audit_unavailable` and nothing runs.
8. **Execute, or confirm first.**
   - `Approved`: go to step 9.
   - `NeedsConfirmation`: after `RateLimiter.try_mint`, `ChallengeLedger.issue` opens a single-use challenge
     bound to client, tool, argument digest, resolved ids, policy hash and an absolute deadline. The adapter
     answers with a confirmation round (section 6). Nothing has run.
   - `Refused`: a `refused` envelope, except that `out_of_scope` is answered `miss / no_match`, byte for
     byte what a target that does not exist gets. Only a NEVER refusal names targets, and only the ones
     the caller had named itself.
9. **Executor.** `ActionRunner.execute` refuses an action its `ApprovalSeal` does not cover, answers a
   repeated (client, idempotency key, digest) from its cache, refuses a reused key with other arguments,
   and otherwise calls `ServiceCaller.call_service` once per entity, each bounded to 5 seconds with
   `wait_at_most`, at most four at a time. The run is a task the executor OWNS (its `aclose` drains it at
   shutdown), shielded from the client's cancellation, and it writes the EXECUTION audit record itself, so
   the record exists even when the client has hung up.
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
whatever the seal says. A state the seal rejects never reaches a use case; the adapter wraps the SDK's
codec so that the rejection is at least logged and counted (`confirmation.state.rejected`).

- **Soft** (KEY_ALONE tier, asked when the turn had no wake word or media is playing): the round carries a
  yes/no form. The client asks the person (a spoken code word, a knob press) and retries with the answer.
  This defeats a television talking to the node. It does not defeat a compromised node, which is why it
  is only ever accepted for the KEY_ALONE tier; `ApprovedAction` itself refuses a WITNESS action whose
  proof is a client's yes.
- **Witness** (everything wider): the round carries state only. The client speaks the server-authored
  prompt once and retries; each retry long-polls about ten seconds for evidence. Evidence is something the
  SERVER observes through Home Assistant: an off-to-on edge of the `binary_sensor` pinned to that client by
  domain, platform and unique id, from a real `off`, settled for ten seconds beforehand, of LOCAL origin,
  confirmed against the entity's live state, and observed after the mint and before the deadline. A press
  before the request proves nothing. Nothing the client sends is evidence.

**Nobody but the witness module can make evidence, and nobody but the ledger can hand it on.** A
meta-test allows `Evidence(...)` to be constructed only in `haso_house.witness`. The witness watcher holds
an `EvidenceInbox` (it can offer, nothing else). A use case never passes a proof IN: `ChallengeLedger.consume`
hands back a `ConfirmedChallenge` whose proof is the evidence the ledger itself accepted (or, for a soft
round, a confirmation the ledger stamps). The policy engine still checks that the evidence is this
client's, on this client's pin and LOCAL; `ApprovedAction` checks client, origin and age once more.

**A pin cannot confirm itself.** It is always a `binary_sensor`, which no service of the frozen table
targets; platforms whose sensors software can drive (`mqtt`, `template`, `group`) are refused; two clients
cannot share one.

A retry is free of the rate limit only while it IS the retry of a pending challenge: when the ledger
refuses the id, `CallGuard.charge` takes the token after all. After the long-poll, and before consuming,
the use case looks the client up again, so that a key revoked while its owner walked to the button
confirms nothing. Then it consumes the challenge (single use), takes a NEW snapshot, resolves and
evaluates again with the proof, and refuses with `policy_changed` if the entity ids or the policy hash
differ from what the challenge was bound to. A label added or an entity moved in the meantime therefore
cancels the action.

## 7. One HaLink, three facades, and why enforcement sits at the bottom

In `supervisor` mode the server's credential is admin-equivalent: a single wrong service string could
reach `hassio.host_shutdown`. A policy engine that is right almost always is not good enough for that, so
the last line of defence is structural and sits in the lowest layer:

```
                     HaLink   one connection, one credential, a CLOSED set of typed requests
                        |
        +---------------+----------------+
     VoiceHa        OperatorHa       WitnessHa          (HouseholdHa: deferred)
  ServiceCaller   DiagnosticsReader  WitnessFeed
  SentenceRecogniser
  RecorderReader
```

- The link accepts only the request types in `domain/ha_requests.py`. There is no "send this raw command".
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

1. Gate, auth, visibility, turn claims and `CallGuard.admit` exactly as `act`.
2. Recognition comes FIRST. `UtterancePlanner.plan`: the recogniser asks Home Assistant what the sentence
   WOULD do, without executing it. The reply's targets are CANDIDATES: the matcher filters by name, area
   and domain only. Home Assistant matches a sentence that names no area ("turn on the lights") only when
   it is told which device heard it, so the planner passes the device of the client's `anchor` entity. A
   client without an anchor misses such sentences, silently, and its language model calls `act` instead.
3. The intent table carries, per intent, the filters the stock handler applies (required domains,
   supported features, states). Candidates are narrowed against the snapshot. Sentence triggers, timers and
   intents with no house target are a `miss / not_actionable`; nothing recognised is `miss / not_recognised`;
   nothing left after filtering is `miss / no_match`. Every miss is SILENT, in a tainted session too: on a
   miss the client falls through to its model.
4. The plan has explicit entities, so from here it is `act`: `ProposedAction`, policy, confirmation if
   needed, executor, VoiceHa. The ids policy checked are the ids that run, by construction.
5. Taint is one of the rules policy applies to that plan, so it never comes before recognition:
   `refused / tainted_session` is answered only for a sentence that was recognised as an actionable house
   command, and ONLY when the turn had no wake word. Speech that followed a wake word went from the
   recogniser to the matcher with no model in between, so it cannot carry an injection. Were taint checked
   first, every follow-up sentence of a tainted session would be told to "ask me again after the wake
   word", whatever it was about.

The server never asks Home Assistant to process or handle a sentence itself: that would execute with the
server's credential and no policy.

## 9. Lifecycle and ownership of tasks

Anything with background work exposes `async def run(self) -> None`, which runs until cancelled and cleans
up in `finally`. The container starts them in one task group, in dependency order, and is their only owner:
telemetry, `HaLink.run` (connect, authenticate, resubscribe, reconnect with bounded back-off),
`HouseModel.run` (resync on every `LinkUp` and registry change), `WitnessWatcher.run`, the clients-file
watcher (`KeyRegistry.reload_if_changed` every `clients_reload_s`, and on SIGHUP: this is what makes
revocation take seconds), then the HTTP server. Shutdown is the reverse, and ends with `Executor.aclose`,
which waits for the runs the executor shielded from their callers. Listeners registered with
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

Only `haso_house.ha.link` and `haso_mcp.config` know the difference. In both modes v0.1 binds to localhost
only. When the server and a voice node share one machine they run as separate Unix users, and the node
authenticates with its own scoped key exactly as a remote client would. No Home Assistant credential ever
reaches a client.

## 11. Scope of v0.1, and the roadmap

In v0.1: the two mounts and their tools as listed in `docs/CONTRACTS.md`, the three tiers with soft and
entity-edge witness confirmation, the NEVER list enforced twice, the fast path, the announcement outbox
with the `/hooks/announce` route, per-client rate limits and mint cap, the JSONL audit log with rotation,
revocation within seconds (a changed clients.yaml is picked up by a poll and on SIGHUP), structured
logging, tracing and metrics, `keygen`, `policy-explain`, `reach` and `lint` commands, both deployment modes.

Deferred, in rough order: TLS with a private CA and a LAN listener (v0.1 binds localhost); signed policy
documents and a label lock file; hot reload of policy.yaml; the household mount (calendar, lists, notify)
with its `HouseholdHa` facade; phone-approval and Zigbee-remote witnesses (new `WitnessSource`s); speech
relay routes; the fleet arbiter for multi-room wake; MQTT anchor-device discovery; per-entity cooldowns
and daily actuation budgets; routine audit and trigger-reach lint; registry writes for operators; the
weekly contract job against a Home Assistant beta; an audit record (not only a log line and a counter) for
confirmation states the SDK's seal rejects, which needs a writer the synchronous codec can hand to; an
explicit read-only allow-list so that a voice node may ask whether the front door is locked.

## 12. Threat model, in brief

| Adversary | What they have | What stops them |
|---|---|---|
| **A manipulated model** on an honest node (prompt injection through a web page, a calendar entry, an announcement) | tool calls, in a session the node marks tainted | The node refuses tainted actuation; the server mirrors the taint and refuses too. Claims can only raise a tier. The fast path never sees model output. Reach is bounded by scope whatever the model asks for. |
| **A compromised node or a stolen key** | a valid key; its taint claims and soft "yes" answers are worthless | **KEY_ALONE** bounds it to its own room plus a named shared set, six entities, reversible services, values inside a CONFIGURED clamp, under a rate limit that stale confirmation states and malformed calls cannot get around: the generated `key_alone_reach` list is exactly what such a key can do, and reviewing it is the acceptance test. **WITNESS** needs evidence the server observes itself on a button the key cannot press, bound to one request, single use, with a deadline. **NEVER** is refused twice and mostly unrepresentable. It cannot probe what exists (out of scope looks like absent) and cannot fill the audit log to switch the house off (rotation, coalescing). Revocation is deleting one line of clients.yaml and takes seconds, pending confirmations included. |
| **A network attacker** without a key | packets | Localhost binding in v0.1; the pre-auth gate drops oversized and proxied requests before SDK parsing, pins `Host`, and backs off requests without a valid key (never the valid ones); keys are compared in constant time and only hashes are stored; every 401 and 403 is audited. |
| **A manipulated operator agent** | an operator key | A separate mount with a disjoint tool registry, read-only, no executor in its object graph; results pass an attribute allow-list, are redacted, and mark third-party text as untrusted data; the history of people and device trackers is not served. |
| **Forged confirmation** | the ability to fire events into Home Assistant, or a bug in this server | Evidence must be LOCAL-origin, an edge from a settled `off`, on a `binary_sensor` pinned by domain, platform and unique id (never MQTT, template or group), after the mint, confirmed against live state. Only the witness module can construct it, only the ledger hands it on, and the engine and the approval each check it again. |
| **A television, a visitor, a replayed clip** | sound in the room | A soft confirmation when there was no wake word or media is playing; a witness for anything that matters. |
| **A bug in this server** | everything | The frozen service table with a property test, the independent NEVER re-check, the facade split, unforgeable approvals, a small dependency set, no language model, no fetch tool, no tool that edits keys or policy, and an audit trail. This is the code that deserves the most review. |

Speaker identity is a personalisation hint only. No input of the policy engine has a field that could
carry one, and a test keeps it that way.

Residual risks are stated rather than hidden: a person who does not look can be talked into pressing the
button for the wrong request (the witness tier stays bounded-harm for that reason); occupancy can be
inferred from the states a key may read; a Home Assistant administrator can replace this server's inputs.

## 13. Test doubles: one reading of every port

`haso_house.testing` ships a double for EVERY port, so that a work package never writes its own and all of
them test against the same semantics. A test asserts that each double fits its port.

| Port | Double | What it is |
|---|---|---|
| `Clock`, `IdSource`, `Telemetry` | `FakeClock`, `SequentialIdSource`, `RecordingTelemetry` | virtual time; predictable ids; a STRICT recorder that enforces the catalogue, field types included |
| `HaLink` | `FakeHaLink` over `FakeHouse` (`elm_cottage`) | an in-memory house with injectable failures, held requests that time out on virtual time, disconnects, REMOTE-origin events, area-context sentences |
| the five role ports | `UncheckedHa` | straight through to a link, NO re-check: never use it to show that something is blocked |
| `HouseView`, `TargetLookup` | `StaticHouseView`, `SimpleLookup`, `elm_snapshot` | a fixed snapshot (or none: unsynced); explicit ids, exact areas, `*` |
| `PolicyDecider`, `PolicyExplainer` | `ScriptedPolicy` | queued decisions and explanations; remembers what it was asked |
| `ActionRunner`, `UtterancePlanner` | `RecordingRunner`, `ScriptedPlanner` | reports every entity executed (or failing); queued plans, misses, errors |
| `ChallengeLedger`, `EvidenceInbox` | `FakeChallengeLedger` | a small honest ledger: one pending per client, deadline, single use, proof handed out by the ledger |
| `WitnessSource` | `ScriptedWitnessSource` | queued evidence |
| `ClientDirectory` | `StaticClientDirectory` | VALID, EXPIRED, UNKNOWN; constant-time; `replace` imitates a reload |
| `TaintLedger`, `RateLimiter`, `CallGuard` | `RecordingTaintLedger`, `OpenLimiter`, `RecordingCallGuard` | the monotone rule; buckets a test can empty; admit, charge, conclude recorded |
| `AnnouncementQueue`, `OutboxCue` | `InMemoryAnnouncementQueue`, `RecordingOutboxCue` | ownership, order, expiry, depth; remembered cues |
| `AuditSink`, `OutboxStore`, `KeySource` | `InMemoryAuditSink`, `InMemoryOutboxStore`, `InMemoryKeySource` | each can be told to fail |

The driving ports (`application.py`) are stubbed by the adapter packages themselves: a stub there is three
lines, and what it must return is the subject of those packages' tests.
