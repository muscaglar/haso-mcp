# Telemetry catalogue (v0.1)

Every log event, span and metric that haso-mcp emits is listed here, and nowhere else. The same catalogue
exists as code in `haso_house/ports/telemetry.py` (events and spans), `telemetry_metrics.py` and
`telemetry_fields.py` (label vocabularies and field types); `tests/meta/test_telemetry_doc.py` fails when this
file and that code disagree.
Adding a name means adding it in both places, with a `CHANGELOG.md` line marked **contract**.

## 1. How code emits

Code never imports a logging, tracing or metrics library. It receives the `Telemetry` port
(`haso_house/ports/telemetry.py`) through its constructor and calls six methods:

| Method | Use |
|---|---|
| `event(LogEvent.X, **fields)` | One structured log line. The level comes from the catalogue, not from the caller. An `error`-level event also adds one to `haso_error_events_total`: both implementations do that themselves, so no caller can forget it. |
| `span(SpanName.X, **attributes)` | A context manager around a unit of work. An exception marks the span failed and is re-raised. |
| `count(MetricName.X, amount=1, **labels)` | Add to a counter. |
| `observe(MetricName.X, value, **labels)` | Record one value in a histogram (seconds for durations). |
| `gauge(MetricName.X, value, **labels)` | Set a gauge. |
| `bound(**context)` | Bind context identifiers for the enclosed block. |

Two implementations exist. `haso_house.telemetry.facade` is the production one: structlog (JSON lines in
production, key-value in development), OpenTelemetry and Prometheus. It **fails open** and is time-bounded,
because telemetry must never break the work it observes. `haso_house.testing.RecordingTelemetry` is the
test double, and it is **strict**: an undeclared field, attribute, label or context key, a field or label
VALUE of the wrong type, or the wrong instrument raises `TelemetryContractError`. Every test uses
it, so a slip against this catalogue fails a test instead of shipping. If a stage can fail silently,
that is a missing test.

## 2. Context identifiers, bound once

These seven identifiers are bound with `Telemetry.bound` where they become known and are inherited by
every log line and span below that point, across `await` and into tasks started from there. They are never
passed again as a field or an attribute (a test enforces that).

| Key | Bound by | Where |
|---|---|---|
| `request_id` | `auth.py`, `routes.py` | On entering a tool call (`MountDoor` in `auth.py`, for both MCP servers) or a hook route. Minted by the adapter. |
| `client_id` | `auth.py`, `routes.py`, `witness.py` | `MountDoor`'s outermost middleware or the hook route, from the authenticated key. Never from an argument. `witness.py`: by the witness source and watcher around a press's verdict, from the pin's owner in the client directory (the watcher's task has no request). |
| `client_kind` | `auth.py`, `routes.py` | Same place: `voice`, `operator` or `automation`. |
| `tool` | `auth.py`, `routes.py` | With `request_id`: the entry point's name. |
| `decision_id` | `usecases/actuation.py`, `usecases/operator.py` | Around everything one policy evaluation causes, including execution. |
| `challenge_id` | `challenges.py`, `usecases/actuation.py` | By the challenge book around its own `challenge.minted` and `challenge.expired` (the id exists only then); by the use case around the minted audit record and every retry round of that challenge. |
| `ha_connection_id` | `ha/link.py` | Around each connection's receive loop AND inside every `ask()`: a request runs in its caller's task, which never saw the connection being made. |

`challenge.expired` and `outbox.expired` are housekeeping lines: they are written outside any request's
context, so they never borrow the identifiers of the caller that happened to find them.

Metrics do not inherit log context, so the identifiers that matter for aggregation (`tool`, `client_kind`,
`client_id`) appear on metrics as explicit labels.

## 3. Log events

Levels follow `docs/ENGINEERING.md` section 6: `debug` for developers, `info` for an operator's timeline,
`warning` for something degraded that recovered, `error` for something that failed and needs a human. An
event has exactly one level; if two are needed, there are two events. "Emitted by" names the module, under `src/haso_house/` or `src/haso_mcp/`.

| Event | Level | Fields | Emitted by | Meaning |
|---|---|---|---|---|
| `server.started` | info | `contract`, `mode`, `mounts`, `version` | `app/container.py` | The server accepted its configuration and is serving. |
| `server.stopping` | info | - | `app/container.py` | Shutdown began; background tasks are being cancelled in order. |
| `server.service.crashed` | error | `error_type`, `task` | `app/container.py` | A background service ended on its own (`task` is its task name, `error_type` the exception's class, or `Returned`). The app is shut down and `run()` raises, so the process supervisor restarts the server. |
| `config.loaded` | info | `clients_serial`, `mode`, `policy_serial` | `app/container.py` | Settings, policy.yaml and clients.yaml were validated. |
| `config.invalid` | error | `error_type`, `source` | `config/loader.py` | A configuration source failed validation; the process exits. |
| `http.gate.refused` | warning | `mount`, `rule` | `gate.py` | The pre-authentication gate turned a request away, or closed a connection that is not HTTP (`not_http`). |
| `auth.failed` | warning | `failure`, `mount` | `auth_journal.py` | A request was answered 401 or 403; `failure` says which of the five reasons. |
| `auth.backoff` | warning | `mount`, `seconds` | `gate.py` | Repeated requests without a valid key from one peer started a back-off. |
| `tool.call.finished` | info | `contract`, `duration_ms`, `reason`, `status` | `usecases/admission.py` | A tool call was answered (any status). |
| `tool.call.crashed` | error | `error_type` | `auth.py`, `routes.py` | An exception escaped a use case (a tool, or the announce hook): a bug. |
| `tool.call.denied` | warning | `mount` | `auth.py` | A key called a tool its scopes do not open; answered "unknown tool". |
| `confirmation.requested` | info | `kind` | `voice_server.py` | A confirmation round was sent to the client. |
| `confirmation.state.rejected` | warning | `cause` | `confirmation.py` | An echoed confirmation state was rejected before any use case ran. |
| `hook.announce` | info | `reason`, `status` | `routes.py` | The announce hook answered an authenticated call. A 401 is reported by the gate as `auth.failed`; a call its caller abandoned is not reported. |
| `ha.link.connecting` | debug | `attempt`, `mode` | `ha/link.py` | A connection attempt started. |
| `ha.link.up` | info | `attempt`, `ha_version` | `ha/link.py` | Authenticated and resubscribed. |
| `ha.link.down` | warning | `cause`, `retry_in_s` | `ha/link.py` | The connection was lost; a retry is scheduled. |
| `ha.link.auth_rejected` | error | `mode` | `ha/link.py` | Home Assistant refused the credential. |
| `ha.link.cleartext` | warning | - | `app/container.py` | Once at start-up: `ha_url` is `ws://` to a host other than this machine, so the long-lived token crosses the network unencrypted on every connect. |
| `ha.request.failed` | warning | `error_code`, `request` | `ha/link.py` | Home Assistant answered a request with an error, or the codec refused it (`codec_refused_request`: nothing was sent) or could not read the reply (`undecodable_reply`). |
| `ha.request.timed_out` | warning | `request`, `timeout_s` | `ha/link.py` | A request got no reply in the time its caller allowed. |
| `ha.event.dropped` | warning | `error_type` | `ha/link.py` | An event frame could not be decoded, or a listener raised on it (`error_type` is then the exception's class). |
| `ha.voice.blocked` | error | `rule_id`, `service` | `ha/facades.py` | The facade's own re-check fired: the engine let something through. `rule_id` is a NEVER rule id, or `unknown_target`, `unaudited_script`, `unaudited_scene`, `unaudited_target`, or `malformed_call` (a call that breaks its own invariants). |
| `house.sync.finished` | info | `areas`, `duration_ms`, `entities`, `generation` | `house_model.py` | Registries and states were reloaded. |
| `house.sync.failed` | error | `error_type` | `house_model.py` | A reload failed; the mirror stays unsynced. |
| `house.sync.starved` | warning | `consecutive` | `house_model.py` | Three loads in a row were superseded: the registries change faster than a load completes. Said once per starvation; the count starts again after a load that was served or that failed by itself. |
| `house.unsynced` | warning | `cause` | `house_model.py` | The mirror stopped serving snapshots. |
| `resolver.resolved` | debug | `matched`, `status` | `resolver.py` | A selector was resolved. |
| `policy.loaded` | info | `clamps`, `never_rules`, `routines`, `serial` | `policy/document.py` | A policy document was parsed. |
| `policy.decision` | info | `confirmed`, `entity_count`, `outcome`, `policy_serial`, `reason`, `tier` | `policy/engine.py` | The engine decided on a proposed action. |
| `policy.never.blocked` | warning | `entity_count`, `rule_id` | `policy/engine.py` | A target matched the NEVER list (also when the refusal names another reason). |
| `policy.clamped` | info | `clamp_id` | `policy/engine.py` | A clamp changed a requested value. |
| `executor.finished` | info | `duration_ms`, `executed`, `failed`, `replayed`, `services` | `executor.py` | An approved action ran. |
| `executor.call.failed` | warning | `error_code`, `service`, `status` | `executor.py` | One entity's service call did not succeed. |
| `executor.idempotency.conflict` | warning | - | `executor.py` | A key was reused with other arguments. |
| `executor.forged_approval` | error | - | `executor.py` | An action not covered by the executor's seal was refused. |
| `fast_path.planned` | info | `candidates`, `intent`, `kept`, `outcome`, `source` | `fast_path/planner.py` | The fast path planned or missed a sentence. |
| `challenge.minted` | info | `entity_count`, `kind`, `ttl_s` | `challenges.py` | A confirmation challenge was opened. |
| `challenge.superseded` | info | `kind` | `challenges.py` | A newer request cancelled a pending challenge. |
| `challenge.refused` | warning | `reason` | `challenges.py` | A retry was refused (unknown, expired, mismatch, rounds). |
| `challenge.consumed` | info | `kind`, `rounds`, `waited_ms` | `challenges.py` | A challenge was confirmed and closed. |
| `challenge.expired` | info | `kind`, `rounds` | `challenges.py` | A challenge reached its deadline unconfirmed. |
| `challenge.declined` | info | `kind` | `challenges.py` | The person said no, or the client was revoked while it waited. |
| `witness.evidence.accepted` | info | `evidence_kind` | `challenges.py` | A pinned witness produced valid evidence. |
| `witness.evidence.rejected` | warning | `evidence_kind`, `verdict` | `challenges.py`, `witness.py` | A change on a pinned witness failed an evidence rule. While the house is unsynced a pin cannot be recognised, so `unconfirmed` then counts every entity of a pin's domain that turned on: an upper bound on the presses lost. |
| `witness.source.failed` | error | `error_type`, `evidence_kind` | `witness.py` | A witness source raised while examining a state change: a bug. The event was dropped. |
| `taint.raised` | info | `cause` | `taint.py` | A session became tainted, or an ACTUATING call carried no usable claim. Cause `forgotten_taint`: a tainted session of this client was pushed out of the ledger by its per-client cap, so its unknown sessions are presumed tainted for one retention time. Never for `node_hello`, `outbox_ack` or a resource read: those carry no claim by design and name no session. |
| `taint.claim.contradicted` | warning | - | `taint.py` | A client claimed a clean session the server holds as tainted. |
| `ratelimit.limited` | warning | `bucket` | `ratelimit.py` | A client ran out of tokens. |
| `outbox.queued` | info | `priority`, `tainted`, `ttl_s` | `outbox.py` | An announcement was queued. |
| `outbox.delivered` | info | `items`, `tainted` | `outbox.py` | A node read its pending announcements. Once per item per process, when a read first hands it over: re-polls and empty polls emit nothing. |
| `outbox.acked` | info | `result` | `outbox.py` | A node acknowledged an announcement. |
| `outbox.expired` | info | `items` | `outbox.py` | Announcements were dropped unacknowledged: past their expiry, or beyond the depth cap at load. |
| `outbox.store.failed` | error | `error_type`, `operation` | `outbox.py`, `usecases/announcements.py` | The durable outbox store failed. The announcement use case reports a bounded enqueue (`put`) or acknowledgement (`discard`) it gave up on (`error_type` `TimeoutError`): the item may then be queued or removed with no audit record. |
| `outbox.store.repaired` | warning | `lines`, `tidied` | `app/container.py` | At start-up the outbox file had `lines` unreadable lines, or could not be tidied (`tidied` false); the damaged original is kept beside it as `<name>.damaged`. Emitted once after the outbox has loaded, from what the store reports. |
| `audit.write.failed` | error | `error_type`, `kind` | `audit.py` and every caller of `record_within` | An audit record could not be written. The sink reports a write that FAILED. A caller reports, once, a write it gave up on after its bounded wait (`error_type` `TimeoutError`; the record may still land, a worker thread cannot be cancelled) or an error the port does not declare (its class name); it never repeats the sink's own report. |
| `keys.loaded` | info | `all_area_clients`, `clients`, `serial` | `keys.py` | clients.yaml was (re)loaded. `all_area_clients` counts the clients whose `key_alone` or `witness_scope` says `areas: all`: above zero, read `haso-mcp reach`. |
| `keys.load.failed` | error | `error_type` | `keys.py` | A reload failed; the previous document stays in force, so revocations in the file on disk are NOT. On the 5-second poll an identical failure is logged at once and then once an hour; a different failure, a forced reload and a failure after a success always log. |
| `keys.expiring` | warning | `days_left`, `key_owner` | `keys.py` | A client's longest-lived key expires within 14 days, or already has. After every load, and at most once a day between loads. |
| `node.hello` | info | `compatible`, `contract_max`, `contract_min`, `node_name`, `node_version` | `usecases/announcements.py` | A node said hello (also its 30 s heartbeat). |
| `reads.answered` | debug | `entities`, `kind`, `source` | `usecases/reads.py` | A voice read was answered. |
| `operator.read` | info | `redacted`, `rows` | `usecases/operator.py` | An operator read was SERVED (status `ok`, `policy_explain` included). `rows` is the number of rows sent; `redacted` the number of values dropped, masked or cut, never the values. |
| `telemetry.export.failed` | warning | `error_type`, `exporter` | `telemetry/facade.py` | An exporter failed; telemetry fails open. Logged for the first failed batch of an outage, counted for every one. Also when the facade drops a metric whose label values are not of the declared type, or a NaN. |

### Field and attribute types

A name is not enough: a field called `service` could still be handed an entity id, and one called
`reason` a sentence. So every field and span-attribute NAME also declares what it may hold, in
`telemetry_fields.FIELD_TYPES`, and the recording double refuses anything else. One name has one meaning
wherever it appears, which is why a few list more than one enum. A **token** is a string of at most 64
characters without white space (an exception class name, a rule id, a version): long enough for those,
too strict for a sentence. `None` is always allowed.

| Name | May hold |
|---|---|
| `all_area_clients` | integer |
| `areas` | integer |
| `attempt` | integer |
| `bucket` | `RateBucket` |
| `candidates` | integer |
| `cause` | `LinkDownReason` or `TaintCause` or `UnsyncCause` or `StateRejection` |
| `clamp_id` | token |
| `clamps` | integer |
| `clients` | integer |
| `clients_serial` | integer |
| `compatible` | boolean |
| `confirmed` | boolean |
| `consecutive` | integer |
| `contract` | integer |
| `contract_max` | integer |
| `contract_min` | integer |
| `days_left` | number |
| `duration_ms` | number |
| `entities` | integer |
| `entity_count` | integer |
| `error_code` | token |
| `error_type` | token |
| `evidence_kind` | `EvidenceKind` |
| `executed` | integer |
| `exporter` | `Exporter` |
| `failed` | integer |
| `failure` | `AuthFailure` |
| `generation` | integer |
| `ha_version` | token |
| `intent` | token |
| `items` | integer |
| `kept` | integer |
| `key_owner` | token |
| `kind` | `ConfirmationKind` or `AuditKind` or `QueryKind` |
| `lines` | integer |
| `matched` | integer |
| `mode` | token |
| `mount` | `Mount` |
| `mounts` | list of tokens |
| `never_rules` | integer |
| `node_name` | token |
| `node_version` | token |
| `operation` | `StoreOperation` |
| `outcome` | `DecisionOutcome` or `FastPathOutcome` or `WaitOutcome` |
| `policy_serial` | integer |
| `priority` | `OutboxPriority` |
| `reason` | `ReasonCode` |
| `redacted` | integer |
| `replayed` | boolean |
| `request` | `HaRequestKind` |
| `result` | `AckResult` or `RequestResult` or `SyncResult` |
| `retry_in_s` | number |
| `rounds` | integer |
| `routines` | integer |
| `rows` | integer |
| `rule` | `GateRule` |
| `rule_id` | token |
| `seconds` | number |
| `serial` | integer |
| `service` | `HouseService` |
| `services` | list of tokens |
| `source` | `ConfigSource` or `RecognitionSource` or `ReadSource` |
| `status` | `EnvelopeStatus` or `CallStatus` or `ResolutionStatus` |
| `status_class` | `StatusClass` |
| `tainted` | boolean |
| `task` | token |
| `tidied` | boolean |
| `tier` | `Tier` |
| `timeout_s` | number |
| `ttl_s` | number |
| `verdict` | `EvidenceVerdict` |
| `version` | token |
| `waited_ms` | number |

`error_type` is an exception class name and `error_code` is Home Assistant's short error code; neither is
ever a message. `rule_id` and `clamp_id` are the stable ids from the NEVER list and from policy.yaml.
`services` and `mounts` list dotted service names and mount names. `intent` is a Home Assistant intent
name. `node_name` and `node_version` are the only client-supplied strings that are logged; `NodeManifest`
restricts them to letters, digits and `._+-`. `key_owner` is a client id.

### Events worth an alert

| Event | Why |
|---|---|
| `ha.voice.blocked`, `executor.forged_approval` | Should be impossible. The two independent checks disagree, or something tried to run an approval no policy engine minted. |
| `policy.never.blocked` | Somebody asked for a lock, an alarm or the server rack. Expected to be rare. |
| `witness.evidence.rejected` with verdict `not_local` | A forged (REMOTE origin) confirmation was attempted. |
| `witness.source.failed` | A bug in a witness source: presses are being lost. |
| `taint.claim.contradicted` | A client says its session is clean while the server knows it delivered untrusted text into it: a confused or a lying node. |
| `confirmation.state.rejected` | A confirmation state was forged, swapped between tools or clients, or replayed after its seal expired. |
| `auth.backoff`, `http.gate.refused`, `auth.failed` with `expired_key` or `suspended` | Probing from the network, or a revoked node that is still running. |
| `audit.write.failed` | Actuation may be failing closed (`audit_unavailable`): look at `kind` and `error_type`. |
| `ha.link.auth_rejected` | The Home Assistant credential stopped working. |
| `server.service.crashed` | A bug: a background service ended on its own and the server stopped to be restarted. |
| `house.sync.starved` | Every tool answers `unavailable` while Home Assistant is up: something changes the registries faster than a load completes. |
| `tool.call.crashed` | A bug. The client is answered `isError` over HTTP 200 and the call never reaches `haso_tool_calls_total`, so this is the only signal. |
| `keys.load.failed` | A revocation written to clients.yaml is NOT in force. |
| `outbox.store.failed` | Announcements are not durable, or are being lost. |

Every `error`-level event is counted in `haso_error_events_total{event}`, so each row above that is an
error can page from `/metrics` without a log pipeline (section 5 has the rules).

## 4. Spans

Every unit of work a user would notice is a span. The MCP SDK emits its own server span per JSON-RPC message
(tracer `mcp-python-sdk`, name `tools/call <tool>`); our `tool.call` span nests inside it, so a trace reads
`http.request` > `tools/call act` > `tool.call` > `policy.evaluate` / `executor.execute` > `executor.call` >
`ha.request`. Spans carry the bound context as attributes in addition to the ones below, and their
attribute values are typed by the same table as log fields.

| Span | Attributes | Parent | Emitted by | Covers |
|---|---|---|---|---|
| `http.request` | `mount`, `status_class` | root | `gate.py` | One HTTP request, from the gate onwards. |
| `tool.call` | `reason`, `status` | the SDK's `tools/call <tool>` server span | `auth.py` | One tool call, around the use case. |
| `hook.announce` | `reason`, `status` | `http.request` | `routes.py` | One announce-hook call. |
| `resolver.resolve` | `matched`, `status` | `tool.call` | `resolver.py` | Selector to entities. |
| `policy.evaluate` | `entity_count`, `outcome`, `reason`, `tier` | `tool.call` | `policy/engine.py` | One policy evaluation. |
| `fast_path.plan` | `outcome`, `source` | `tool.call` | `fast_path/planner.py` | Recognise and filter candidates. |
| `challenge.wait` | `kind`, `outcome` | `tool.call` | `challenges.py` | One long-poll for witness evidence. |
| `executor.execute` | `entity_count`, `executed`, `failed`, `replayed` | `tool.call` | `executor.py` | One approved action. |
| `executor.call` | `service`, `status` | `executor.execute` | `executor.py` | One entity's service call. |
| `ha.request` | `request`, `result` | whatever is current | `ha/link.py` | One request to Home Assistant. |
| `house.sync` | `entities`, `generation`, `result` | root (background) | `house_model.py` | One reload of the mirror. |

## 5. Metrics

Every decision is a counter and every wait is a histogram. Names are Prometheus names; durations are in
seconds; counters end in `_total`. `/metrics` serves them in the Prometheus text format.

| Metric | Type | Unit | Labels (value type) | Emitted by |
|---|---|---|---|---|
| `haso_http_requests_total` | counter | 1 | `mount` (Mount), `status_class` (StatusClass) | `gate.py` |
| `haso_gate_refusals_total` | counter | 1 | `mount` (Mount), `rule` (GateRule) | `gate.py` |
| `haso_auth_failures_total` | counter | 1 | `mount` (Mount), `failure` (AuthFailure) | `auth_journal.py` |
| `haso_tool_calls_total` | counter | 1 | `tool` (EntryPoint), `status` (EnvelopeStatus), `client_kind` (ClientKind) | `usecases/admission.py` |
| `haso_tool_call_duration_seconds` | histogram | s | `tool` (EntryPoint) | `usecases/admission.py` |
| `haso_tool_refusals_total` | counter | 1 | `tool` (EntryPoint), `reason` (ReasonCode) | `usecases/admission.py` |
| `haso_tool_denials_total` | counter | 1 | `mount` (Mount) | `auth.py` |
| `haso_confirmation_state_rejections_total` | counter | 1 | `cause` (StateRejection) | `confirmation.py` |
| `haso_policy_decisions_total` | counter | 1 | `tool` (EntryPoint), `tier` (Tier), `outcome` (DecisionOutcome) | `policy/engine.py` |
| `haso_policy_evaluate_duration_seconds` | histogram | s | - | `policy/engine.py` |
| `haso_never_blocks_total` | counter | 1 | `layer` (PolicyLayer) | `ha/facades.py`, `policy/engine.py` |
| `haso_resolver_duration_seconds` | histogram | s | - | `resolver.py` |
| `haso_executor_calls_total` | counter | 1 | `service` (HouseService), `status` (CallStatus) | `executor.py` |
| `haso_executor_duration_seconds` | histogram | s | - | `executor.py` |
| `haso_idempotent_replays_total` | counter | 1 | - | `executor.py` |
| `haso_challenges_total` | counter | 1 | `kind` (ConfirmationKind), `event` (ChallengeEvent) | `challenges.py` |
| `haso_challenge_wait_seconds` | histogram | s | `kind` (ConfirmationKind), `outcome` (WaitOutcome) | `challenges.py` |
| `haso_witness_evidence_total` | counter | 1 | `verdict` (EvidenceVerdict) | `challenges.py`, `witness.py` |
| `haso_taint_raised_total` | counter | 1 | `cause` (TaintCause) | `taint.py` |
| `haso_taint_contradictions_total` | counter | 1 | - | `taint.py` |
| `haso_rate_limited_total` | counter | 1 | `bucket` (RateBucket), `client_kind` (ClientKind) | `ratelimit.py` |
| `haso_fast_path_total` | counter | 1 | `outcome` (FastPathOutcome) | `fast_path/planner.py` |
| `haso_ha_link_up` | gauge | 1 | - | `ha/link.py` |
| `haso_ha_reconnects_total` | counter | 1 | `cause` (LinkDownReason) | `ha/link.py` |
| `haso_ha_requests_total` | counter | 1 | `request` (HaRequestKind), `result` (RequestResult) | `ha/link.py` |
| `haso_ha_request_duration_seconds` | histogram | s | `request` (HaRequestKind) | `ha/link.py` |
| `haso_house_entities` | gauge | 1 | - | `house_model.py` |
| `haso_house_snapshot_age_seconds` | gauge | s | - | `house_model.py` |
| `haso_house_syncs_total` | counter | 1 | `result` (SyncResult) | `house_model.py` |
| `haso_outbox_items_total` | counter | 1 | `event` (OutboxEvent) | `outbox.py` |
| `haso_outbox_depth` | gauge | 1 | `client_id` (client id) | `outbox.py` |
| `haso_audit_records_total` | counter | 1 | `kind` (AuditKind) | `audit.py` |
| `haso_audit_write_failures_total` | counter | 1 | - | `audit.py` and every caller of `record_within` |
| `haso_audit_write_duration_seconds` | histogram | s | - | `audit.py` |
| `haso_key_days_until_expiry` | gauge | d | `client_id` (client id) | `keys.py` |
| `haso_node_hellos_total` | counter | 1 | `client_id` (client id), `compatible` (bool) | `usecases/announcements.py` |
| `haso_telemetry_export_failures_total` | counter | 1 | `exporter` (Exporter) | `telemetry/facade.py` |
| `haso_error_events_total` | counter | 1 | `event` (ErrorEvent) | `telemetry/facade.py` |
| `haso_contract_version` | gauge | 1 | - | `app/container.py` |

### Label cardinality is bounded by construction

A label value is a member of a closed enum, a bool, or a client id, and nothing else can be one: the
catalogue declares each label's **type**, `MetricSpec` refuses a free-string label other than `client_id`,
and the recording double refuses a value of the wrong type. An entity id, an area, a routine name, a
sentence or an error message therefore has no way to become a label. `client_id` is bounded by
clients.yaml (a handful of entries). A test asserts that no metric can exceed 600 series in the worst case.
A `None` label value is exported as `none` (the tier of a request refused before it was placed in one); a
non-string enum is exported as its lower-cased member name (`light_turn_on`).

Notes on single metrics. `haso_house_syncs_total{result="superseded"}` counts loads that the house or the
connection overtook: they are dropped, and the load that follows reports `ok` or `failed`.
`haso_house_snapshot_age_seconds` is the age of the last COMPLETE load, served or not; it is written when a
snapshot is asked for, when a sync finishes and when a reload fails, so it moves with traffic and retries, not
on a timer. `haso_house_entities == 0` is the unsynced signal. `haso_key_days_until_expiry` is the days until
a client's longest-lived key expires, and `+Inf` when nothing of the client can expire. `haso_outbox_depth`
counts unexpired items only and never exceeds 32. `haso_error_events_total` adds one for every `error`-level
log line, whoever wrote it, under the event's name (`ErrorEvent` is exactly the `error` rows of section 3).
Every series exists at zero from start-up, so `increase(haso_error_events_total[5m]) > 0` also catches the
FIRST occurrence of an event. `keys.load.failed` is written, and so counted, only once an hour while a failure
lasts: alert on it with a longer window, `increase(haso_error_events_total{event="keys.load.failed"}[65m]) > 0`.

Histogram buckets (seconds), set by the telemetry package: request and tool durations
`0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10`; `haso_challenge_wait_seconds`
`1, 2, 5, 10, 20, 30, 45, 60`.

## 6. Redaction rules

1. **Never emitted, at any level:** an API key or its hash, the Home Assistant token, an `Authorization`
   header, a sealed `request_state`, an outbox URI or its token, audio.
2. **Never emitted as a field, attribute or label:** an entity id, an area or entity name, what a person said
   (`transcript`, utterance text), what a third party wrote (announcement text, logbook and system-log
   messages, Home Assistant error messages), state attributes. Entity ids live in the **audit log**, which
   exists for that purpose and is not telemetry. Counts (`entity_count`, `matched`, `items`) are emitted
   instead. The typed field table above is how this rule is ENFORCED rather than hoped for.
3. **Personal content** may be logged only at `debug` and only when the explicit `log_content` setting is on.
   v0.1 declares no event that carries any, so turning the setting on changes nothing yet.
4. The structlog **redaction processor** is a backstop, not a licence. It drops any key named `authorization`,
   `token`, `key`, `secret`, `password`, `request_state`, `transcript`, `text` or `say`, and replaces any string
   value longer than 256 characters with its length (`<300 characters>`, `<640 bytes>`). The same rule is
   applied to span attributes before they reach OpenTelemetry.
5. Exception messages are not logged; `error_type` carries the class name. Tracebacks go to `debug` only.
