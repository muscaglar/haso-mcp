# Changelog

All notable changes are recorded here. Changes to a public contract (a tool schema, a configuration key,
a log event name or a metric name) are marked **contract**.

## Unreleased

- First public skeleton.
- **contract** Contract version 1 is frozen in `docs/CONTRACTS.md`: the `ToolEnvelope`, the turn claims under
  the request `_meta` key `io.github.voice-node/turn`, the tools of `/voice/mcp` and `/operator/mcp`, the
  resources, the confirmation rounds, `POST /hooks/announce`, and the schemas of `clients.yaml`,
  `policy.yaml` and the audit record.
- **contract** The telemetry catalogue of v0.1 is frozen in `docs/TELEMETRY.md` and mirrored in code; a
  meta-test keeps the two equal.
- The domain types, the ports, a test double for every port (`haso_house.testing`, with the fictional
  house "Elm Cottage") and the layer contracts are in place; `docs/ARCHITECTURE.md` describes them. The
  build now ships both import packages, `haso_house` and `haso_mcp`.
- **contract** The example `clients.yaml` and `policy.yaml` of `docs/CONTRACTS.md` ship as
  `tests/fixtures/elm_clients.yaml` and `tests/fixtures/elm_policy.yaml`. Entities are referenced by
  `{domain, platform, unique_id}`.
- **contract** `docs/CONTRACTS.md` 1: clarified with no wire change. Every status is `isError: false`; absent fields are omitted, never `null`; every `refused`, `unavailable` and `partial` envelope carries `say`; `needs_confirmation` is never a tool result; a crash is `isError: true` with a fixed text and no structured content; which `contract` is stamped once a version 2 exists.
- **contract** `docs/CONTRACTS.md` 2: turn claims accompany calls made inside a turn. `node_hello`, `outbox_ack` and resource reads carry none, which raises no warning and no taint metric; `sources` are opaque labels; a `session_id` must not repeat after a node restart.
- **contract** `docs/CONTRACTS.md` 3: no tool publishes an `outputSchema` and no schema uses `x-mcp-header`; unknown request `_meta` keys are ignored; the idempotency key is identical across the rounds of one call and unique otherwise.
- **contract** `handle_utterance` recognises first: `refused / tainted_session` is answered only for a recognised actionable sentence, and any other sentence is a silent miss even in a tainted session.
- **contract** `node_hello`: `manifest.name` is the node software's name; a `contract_unsupported` refusal has no `detail`; `outbox_uri` lives as long as the server process and is adopted from every hello. `outbox_ack`: any accepted acknowledgement removes the item; `outbox_item_unknown` is final.
- **contract** `docs/CONTRACTS.md` 4: an outbox read answers one JSON text item; the item fields are tabled; contract 1 has no `kind` and no `expires_in_s`; delivery is at least once; every refused read is "Unknown resource"; every read that returns a tainted item taints the client's sessions.
- **contract** `docs/CONTRACTS.md` 5: the exact JSON of a confirmation round and of its retry. The elicitation capability is not required; any tool result ends the rounds; clients need a request timeout above 25 s; reporting a decline is optional.
- **contract** `docs/CONTRACTS.md` 11 (new): which failures are HTTP statuses, which are JSON-RPC errors and which are envelopes.
- **contract** Evidence dated up to one second ahead of the server's clock is accepted by ALL three layers that check it (the challenge ledger, the policy engine, the approval): `EVIDENCE_CLOCK_TOLERANCE_S` now lives in `domain/challenges.py`. Before, the ledger consumed such a challenge and the engine then answered `challenge_mismatch`.
- **contract** `AuditReadError` is defined beside the `AuditSink` port (`ports/stores.py`) and declared by `AuditSink.tail`; the operator tool `audit_tail` answers `unavailable / history_unavailable` for it by name. `InMemoryAuditSink.failing` fails `tail` as well.
- **contract** Operator tools: `zone` joins `person` and `device_tracker` in `OCCUPANCY_DOMAINS` (a zone's state counts the people in it). `history` and `logbook` of a zone are `refused / invalid_arguments` at the door, and `entity_get` leaves its state out.
- **contract** `ExplainRequest` (the arguments of `policy_explain`) refuses a blank sentence and one over 500 characters itself, as `UtteranceRequest` does; every caller (the adapter, the CLI) gets `invalid_arguments` before a use case runs.
- **contract** `wait_at_most` moved from `haso_house.clock` to `haso_house.ports.clock`, beside the `Clock` port it is built on, so the adapter (which sees ports only) bounds its waits with it; the private copies in `haso_mcp/auth_journal.py` and `haso_mcp/routes.py` are gone. The layer contract now also forbids use cases to import `haso_house.clock` and `haso_house.identifiers`.
- **contract** `VoiceHa(..., *, clock)` and `JsonlAuditLog(..., *, clock)` REQUIRE the injected `Clock` (both were optional, with a silent fall-back: an unmeasured recorder queue, a core module that built its own `SystemClock`). `TargetResolver(clock, telemetry)` and `ExplainService(..., clock)` require it as well. The composition root passes its one clock to all four.
- Lint: `PLR0917` is ignored project-wide next to `PLR0913` (constructors take their collaborators); seven `noqa` comments are gone. The `requires_extra` marker takes a MODULE name and no longer breaks collection when a parent package is missing. `jsonschema` is a declared development dependency.
- The meta-test for `__init__.py` follows `docs/ENGINEERING.md` section 1: a package may re-export its public names when it lists them in `__all__`.
- **contract** `ServiceCaller.call_service` declares `InvalidValueError` (a call that breaks `ServiceCall`'s invariants; nothing was sent), and the executor records it as `blocked / malformed_call`, not as `failed`, so the facade's and the executor's block counters agree. `EntityOutcome.error_code` documents the executor's own codes.
- `Recogniser(recogniser)` no longer takes a `Telemetry` it never used.
- **contract** Telemetry: new event `witness.source.failed` (error; `error_type`, `evidence_kind`). A witness source that raises is reported as the bug it is, for every event it cost; it is no longer counted as a rejected press with verdict `unconfirmed`.
- **contract** Telemetry: new `GateRule` value `not_http`. A connection that is not HTTP (a WebSocket) is still closed before the app sees it, and is now logged as `http.gate.refused` and counted in `haso_gate_refusals_total`.
- **contract** Telemetry: new `SyncResult` value `superseded` (a house load the house or the connection overtook is counted in `haso_house_syncs_total` and closes its `house.sync` span with that result, instead of leaving no trace); the `UnsyncCause` value `sync_failed`, which a fail-closed mirror could never emit, is gone.
- **contract** Every `ChallengeError` carries its refusal as `reason` (`ports/challenges.py`); the two parallel tables in the challenge book and the actuation use case are gone.
- **contract** Telemetry: the challenge book binds `challenge_id` around its own `challenge.minted` line (no caller can: the id does not exist before the mint), so a mint can be joined to its retries in the log.
- **contract** `node_hello`: `contract_min` and `contract_max` are published with `"maximum": 1000000` (both are logged as sent); `NodeManifest` enforces it (`MAX_CONTRACT_NUMBER`). Tightening only: a node sends 1.
- The documented defaults and limits `DEFAULT_LANGUAGE` (`en-GB`), `DEFAULT_ROWS` (50), `MAX_ACK_ANSWER_LENGTH` (300) and `MAX_CONTRACT_NUMBER` live in the domain; `haso_mcp/schemas.py` and `haso_mcp/arguments.py` lost their private copies.
- **contract** (test doubles) `FakeRecorder.history` answers in the shape of the real reply: per entity the state the window BEGAN in, stamped with the window's start, then the changes inside it (the real request sets `include_start_time_state`). The package-local double that imitated this is gone.
- **contract** Audit record: new optional field `mount` (`voice`, `operator`, `hooks`), set on `auth` records, so the trail says on which surface a key was refused.
- **contract** Telemetry: new `TaintCause` value `forgotten_taint`. A session presumed tainted because the per-client cap pushed a tainted one out of the ledger says so, instead of borrowing the cause of the session that was forgotten.
- `Outbox.enqueue` sweeps expired items BEFORE it stores the new one, so the durable write is the last thing it waits for: a caller that gives up on slow housekeeping has queued nothing (before, an item could be queued with no audit record, no cue and a 503 that made the automation say it twice).
- **contract** Telemetry: new event `outbox.store.repaired` (warning; `lines`, `tidied`), with the new fields `lines` (integer) and `tidied` (boolean). The composition root emits it once after the outbox has loaded, when `JsonlOutboxStore.unreadable_lines` or `.compaction_failed` say the file was damaged; until now that repair was silent.
- **contract** `docs/TELEMETRY.md`, no name changed: `audit.write.failed` / `haso_audit_write_failures_total` are also emitted by every caller that bounds its wait for an audit write (executor, admission-limits, usecases-actuation, usecases-reads-node, http-gate), and `outbox.store.failed` by usecases-reads-node, each only for a wait it gave up on or an undeclared error; `tool.call.crashed` is also emitted by the announce hook; the meanings of `hook.announce`, `ha.voice.blocked` (`rule_id` values), `ha.event.dropped`, `ha.request.failed` (the codec's two codes), `outbox.delivered`, `outbox.expired`, `keys.expiring`, `keys.load.failed`, `operator.read` and `telemetry.export.failed` say what the code does; notes on `haso_house_*`, `haso_key_days_until_expiry` and `haso_outbox_depth`.
- **contract** `handle_utterance`: EVERY miss is answered `miss / not_recognised`, silent. `not_actionable`, `no_match` and policy's `out_of_scope` never reach the wire for this tool (a planner knows no scopes, so its reasons would tell a caller which names exist); they stay in `fast_path.planned`, in the DECISION record and in `policy_explain`. A client branches on the status, so nothing changes for it.
- **contract** `docs/CONTRACTS.md`, clarified with no wire change: what checking size before scope reveals (section 1); the `unit` of `act`, the 8-entity cap and the empty selector of `query`, reads that cannot be served (3.1, 4); the operator shapes `admission`, `intent`, `untrusted` (3.2); the SDK's own result `_meta` keys, the 33-second worst case of one retry, the 10-second floor and the 1-second clock tolerance of evidence, `policy_changed` for an edited client (5); the hook's 400 cases, its 500, abandoned calls, what the back-off covers (6); the parser's rules for clients.yaml and policy.yaml, the sliding window of mints, an ignored anchor, key-alone routines being house-wide (7, 8); coalesced admission refusals, `challenge` reasons, what the log drops (9); ranges and forms of the settings, the lock file, supported systems (10).
- **contract** `docs/ARCHITECTURE.md`: the shutdown order is HTTP first, then `Executor.aclose()` while the link, the mirror and the audit sink still run, then the background tasks (it said the executor drains LAST, which would fail every remaining call of a shielded run); the mirror's quiet period and retry back-off; rejected confirmation states are reported by a middleware around the SDK's boundary.
- **contract** The key-alone reach list of Elm Cottage is checked in as `tests/integration_core/golden/key_alone_reach.txt` (33 entries, generated by the real policy engine); any difference fails a test and must be reviewed line by line. It shows that a `key_alone: true` routine is reachable by EVERY voice client with `house:act`.
- **contract** `confirmation.state.rejected` (and its counter) fires for every confirmation state refused before a use case runs: forged, under another key, sealed for another client, tool, arguments or service, or older than its 70-second seal (cause `seal`), and a state that unsealed but that this server did not write (cause `parse`).
- **contract** The operator tools publish closed input schemas (`haso_mcp/schemas.py`): entity ids carry the entity-id pattern, `entity_ids` holds 1..8, `period_hours` is 1..168 (24), `limit` is 1..200 (50), `registry_list.kind` is `entities`, `areas` or `clients`, and `policy_explain` requires `client` and exactly one of `utterance` and `action`.
- The two MCP servers are complete: `tests/mcp_servers/test_nothing_leaks.py` could not be collected (an undefined name), so the 14 cases that prove nothing a client sent is quoted by the SDK's own span or by a log had never run. They run and pass; the exact JSON of a SOFT and of a WITNESS round is now pinned through the real HTTP stack as well.
- The server starts. `haso_mcp.app.container.Container` is the one composition root: ONE approval seal, ONE NEVER list and ONE key registry are shared by everything that checks them, and `haso_mcp.asgi.build_asgi_app` puts the gate around the two mounts and the plain routes. `clients.yaml` is re-read every `clients_reload_s` and at once on SIGHUP; every load of it, and the policy at start-up, leaves a `config` audit record (`clients_loaded`, `policy_loaded`). A listener that is not on a literal loopback address is refused a second time where it is made. Shutdown drains the executor while the link, the mirror and the audit sink still run. `Overrides` swaps only the outside world for doubles, which is how `tests/app/` runs the whole server with no socket.
- The README is the real one: what the server is and is not, the three tiers in one table, a five-minute start in `standalone` mode, the threat model in one paragraph. It states that v0.1 binds to localhost only.
- `docs/RUNBOOK.md` (new): installing as a service, "a node was stolen" (delete the entry, read `reach`, read the audit trail, issue a new key), what to do when `audit.write.failed` fires, a key that is about to expire, giving a cover a device class. `docs/MAINTAINING.md` (new): the request flow with file names, how to add a tool, a policy rule, a witness source and an operator diagnostic, where to look when something breaks, the tests, what is deliberately not built.
- `deploy/systemd/haso-mcp.service` with `deploy/systemd/haso-mcp.env` (`standalone`: its own Unix user, the Home Assistant token as a systemd credential, loopback, `ExecReload` sends SIGHUP, and `Restart=always` because a SIGHUP that arrives before the server handles it ends the process with what systemd counts as a clean exit) and `deploy/addon/config.yaml` (`supervisor`: the manifest asks for the Home Assistant API and nothing else).
- `examples/clients.yaml` and `examples/policy.yaml`: the Elm Cottage files with comments. Every key hash in them is a placeholder that authenticates nobody, never the hash of a published test key. `examples/test_release_files.py` keeps the examples equal to the Elm Cottage fixtures, the unit and the add-on manifest to their rules (a variable the server does not know is an error there, since the server itself ignores one), and the file names in the documents to the tree. The default test run does not collect it yet: `.venv/bin/pytest examples -q`.

### Internal

Reorganisations with no change of name or behaviour, for whoever reads the history.

- What the two MCP servers did alike, each in its own copy (the outermost middleware, the per-caller tool list and lookup, the caller from the key, the denial report, the `CallContext`, making a message safe before the SDK's span quotes it), is `haso_mcp.auth.MountDoor`; `voice_server.py` went from 486 to 379 lines and `operator_server.py` from 262 to 158. The servers remain two separate objects with disjoint tool registries.
- The shared packages `haso_house.domain`, `haso_house.ports` and `haso_house.testing` have a public surface: their `__init__.py` exports the names other packages use (`__all__`, grouped by theme), and every import in `src/` and `tests/` now reads `from haso_house.domain import X` (or `.ports`, `.testing`). An import-linter contract (`shared-packages-are-imported-whole`) and a meta-test (it covers `tests/` too) forbid reaching into their modules. No name and no behaviour changed; 70 modules became 33.
- `domain/ids.py` + `json_types.py` -> `domain/ids.py` (identifiers and JSON values).
- `domain/entities.py` + `snapshot.py` -> `domain/entities.py`.
- `domain/scopes.py` + `clients.py` + `client_keys.py` -> `domain/clients.py`.
- `domain/entry_points.py` + `turn.py` + `context.py` -> `domain/calls.py`.
- `domain/reasons.py` + `phrases.py` + `envelope.py` -> `domain/envelope.py`.
- `domain/tiers.py` + `actions.py` + `recognition.py` -> `domain/actions.py`.
- `domain/services.py` + `execution.py` -> `domain/services.py`.
- `domain/never.py` + `policy_rules.py` -> `domain/policy.py`.
- `domain/evidence.py` + `challenges.py` + `confirmation.py` -> `domain/challenges.py`.
- `domain/approved.py` + `decisions.py` -> `domain/decisions.py`.
- `domain/resolution.py` + `readings.py` + `diagnostics.py` -> `domain/queries.py`.
- `domain/ha_requests.py` + `house_events.py` -> `domain/ha_messages.py`.
- `domain/outbox.py` + `node.py` + `resources.py` -> `domain/outbox.py`.
- `domain/errors.py` and `domain/audit.py` stay as they were.
- `ports/clock.py` + `ids.py` -> `ports/clock.py` (`Clock`, `wait_at_most`, `IdSource`).
- `ports/telemetry_labels.py` + `telemetry_fields.py` -> `ports/telemetry_fields.py`.
- `ports/telemetry_events.py` + `telemetry.py` -> `ports/telemetry.py`; `ports/telemetry_metrics.py` stays.
- `ports/ha_link.py` + `ha_roles.py` -> `ports/ha.py`.
- `ports/stores.py` + `announcements.py` -> `ports/stores.py`.
- `ports/actuation_path.py` + `challenges.py` + `witness.py` -> `ports/actuation_path.py`.
- `ports/client_state.py` + `admission.py` -> `ports/admission.py`; `ports/application.py` stays.
- `testing/fake_clock.py` + `fake_ids.py` -> `testing/fake_clock.py`.
- `testing/service_effects.py` + `fake_recorder.py` + `fake_house.py` -> `testing/fake_house.py`.
- `testing/fake_ha_link.py` + `unchecked_ha.py` -> `testing/fake_ha_link.py`.
- `testing/static_house.py` + `scripted_policy.py` + `fake_challenge_ledger.py` -> `testing/fake_actuation_path.py`.
- `testing/static_clients.py` + `recording_guard.py` -> `testing/fake_admission.py`.
- `testing/memory_stores.py` + `memory_queue.py` + `recording_cue.py` -> `testing/memory_stores.py`.
- `testing/elm_cottage.py` -> `testing/elm.py` (so the module no longer shares its name with the `elm_cottage()` builder the package exports); `testing/builders.py` and `testing/recording_telemetry.py` stay.
- `tests/domain/test_tiers.py` -> `tests/domain/test_actions.py`; the empty directories `src/haso_house/telemetry_catalogue/` and `tests/telemetry_catalogue/` are gone.
