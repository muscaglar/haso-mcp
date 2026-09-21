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
| `event(LogEvent.X, **fields)` | One structured log line. The level comes from the catalogue, not from the caller. |
| `span(SpanName.X, **attributes)` | A context manager around a unit of work. An exception marks the span failed and is re-raised. |
| `count(MetricName.X, amount=1, **labels)` | Add to a counter. |
| `observe(MetricName.X, value, **labels)` | Record one value in a histogram (seconds for durations). |
| `gauge(MetricName.X, value, **labels)` | Set a gauge. |
| `bound(**context)` | Bind context identifiers for the enclosed block. |

Two implementations exist. `haso_house.telemetry.facade` is the production one: structlog (JSON lines in
production, key-value in development), OpenTelemetry and Prometheus. It **fails open** and is time-bounded,
because telemetry must never break the work it observes. `haso_house.testing.RecordingTelemetry` is the
test double, and it is **strict**: an undeclared field, attribute, label or context key, a field or label
VALUE of the wrong type, or the wrong instrument raises `TelemetryContractError`. Every work package tests
with it, so a slip against this catalogue fails a test instead of shipping. If a stage can fail silently,
that is a missing test.

## 2. Context identifiers, bound once

These seven identifiers are bound with `Telemetry.bound` where they become known and are inherited by
every log line and span below that point, across `await` and into tasks started from there. They are never
passed again as a field or an attribute (a test enforces that).

| Key | Bound by | Where |
|---|---|---|
| `request_id` | mcp-plumbing, routes-config | On entering a tool call (`MountDoor` in `auth.py`, for both MCP servers) or a hook route. Minted by the adapter. |
| `client_id` | mcp-plumbing, routes-config | `MountDoor`'s outermost middleware or the hook route, from the authenticated key. Never from an argument. |
| `client_kind` | mcp-plumbing, routes-config | Same place: `voice`, `operator` or `automation`. |
| `tool` | mcp-plumbing, routes-config | With `request_id`: the entry point's name. |
| `decision_id` | usecases-actuation, usecases-operator | Around everything one policy evaluation causes, including execution. |
| `challenge_id` | challenges-witness, usecases-actuation | By the challenge book around its own `challenge.minted` (the id exists only then); by the use case around the minted audit record and every retry round of that challenge. |
| `ha_connection_id` | ha-link | Around each connection's receive loop AND inside every `ask()`: a request runs in its caller's task, which never saw the connection being made. |

Metrics do not inherit log context, so the identifiers that matter for aggregation (`tool`, `client_kind`,
`client_id`) appear on metrics as explicit labels.

## 3. Log events

Levels follow `docs/ENGINEERING.md` section 6: `debug` for developers, `info` for an operator's timeline,
`warning` for something degraded that recovered, `error` for something that failed and needs a human. An
event has exactly one level; if two are needed, there are two events. "Emitted by" names the work package.

| Event | Level | Fields | Emitted by | Meaning |
|---|---|---|---|---|
| `server.started` | info | `contract`, `mode`, `mounts`, `version` | composition | The server accepted its configuration and is serving. |
| `server.stopping` | info | - | composition | Shutdown began; background tasks are being cancelled in order. |
| `config.loaded` | info | `clients_serial`, `mode`, `policy_serial` | composition | Settings, policy.yaml and clients.yaml were validated. |
| `config.invalid` | error | `error_type`, `source` | routes-config | A configuration source failed validation; the process exits. |
| `http.gate.refused` | warning | `mount`, `rule` | http-gate | The pre-authentication gate turned a request away, or closed a connection that is not HTTP (`not_http`). |
| `auth.failed` | warning | `failure`, `mount` | http-gate | A request was answered 401 or 403; `failure` says which of the five reasons. |
| `auth.backoff` | warning | `mount`, `seconds` | http-gate | Repeated requests without a valid key from one peer started a back-off. |
| `tool.call.finished` | info | `contract`, `duration_ms`, `reason`, `status` | admission-limits | A tool call was answered (any status). |
| `tool.call.crashed` | error | `error_type` | mcp-plumbing, routes-config | An exception escaped a use case (a tool, or the announce hook): a bug. |
| `tool.call.denied` | warning | `mount` | mcp-plumbing | A key called a tool its scopes do not open; answered "unknown tool". |
| `confirmation.requested` | info | `kind` | mcp-servers | A confirmation round was sent to the client. |
| `confirmation.state.rejected` | warning | `cause` | mcp-plumbing | An echoed confirmation state was rejected before any use case ran. |
| `hook.announce` | info | `reason`, `status` | routes-config | The announce hook answered an authenticated call. A 401 is reported by the gate as `auth.failed`; a call its caller abandoned is not reported. |
| `ha.link.connecting` | debug | `attempt`, `mode` | ha-link | A connection attempt started. |
| `ha.link.up` | info | `attempt`, `ha_version` | ha-link | Authenticated and resubscribed. |
| `ha.link.down` | warning | `cause`, `retry_in_s` | ha-link | The connection was lost; a retry is scheduled. |
| `ha.link.auth_rejected` | error | `mode` | ha-link | Home Assistant refused the credential. |
| `ha.request.failed` | warning | `error_code`, `request` | ha-link | Home Assistant answered a request with an error, or the codec refused it (`codec_refused_request`: nothing was sent) or could not read the reply (`undecodable_reply`). |
| `ha.request.timed_out` | warning | `request`, `timeout_s` | ha-link | A request got no reply in the time its caller allowed. |
| `ha.event.dropped` | warning | `error_type` | ha-link | An event frame could not be decoded, or a listener raised on it (`error_type` is then the exception's class). |
| `ha.voice.blocked` | error | `rule_id`, `service` | ha-facades | The facade's own re-check fired: the engine let something through. `rule_id` is a NEVER rule id, or `unknown_target`, `unaudited_script`, `unaudited_scene`, `unaudited_target`, or `malformed_call` (a call that breaks its own invariants). |
| `house.sync.finished` | info | `areas`, `duration_ms`, `entities`, `generation` | house-model-resolver | Registries and states were reloaded. |
| `house.sync.failed` | error | `error_type` | house-model-resolver | A reload failed; the mirror stays unsynced. |
| `house.unsynced` | warning | `cause` | house-model-resolver | The mirror stopped serving snapshots. |
| `resolver.resolved` | debug | `matched`, `status` | house-model-resolver | A selector was resolved. |
| `policy.loaded` | info | `clamps`, `never_rules`, `routines`, `serial` | policy-document-reach | A policy document was parsed. |
| `policy.decision` | info | `confirmed`, `entity_count`, `outcome`, `policy_serial`, `reason`, `tier` | policy-engine | The engine decided on a proposed action. |
| `policy.never.blocked` | warning | `entity_count`, `rule_id` | policy-engine | A target matched the NEVER list (also when the refusal names another reason). |
| `policy.clamped` | info | `clamp_id` | policy-engine | A clamp changed a requested value. |
| `executor.finished` | info | `duration_ms`, `executed`, `failed`, `replayed`, `services` | executor | An approved action ran. |
| `executor.call.failed` | warning | `error_code`, `service`, `status` | executor | One entity's service call did not succeed. |
| `executor.idempotency.conflict` | warning | - | executor | A key was reused with other arguments. |
| `executor.forged_approval` | error | - | executor | An action not covered by the executor's seal was refused. |
| `fast_path.planned` | info | `candidates`, `intent`, `kept`, `outcome`, `source` | fast-path | The fast path planned or missed a sentence. |
| `challenge.minted` | info | `entity_count`, `kind`, `ttl_s` | challenges-witness | A confirmation challenge was opened. |
| `challenge.superseded` | info | `kind` | challenges-witness | A newer request cancelled a pending challenge. |
| `challenge.refused` | warning | `reason` | challenges-witness | A retry was refused (unknown, expired, mismatch, rounds). |
| `challenge.consumed` | info | `kind`, `rounds`, `waited_ms` | challenges-witness | A challenge was confirmed and closed. |
| `challenge.expired` | info | `kind`, `rounds` | challenges-witness | A challenge reached its deadline unconfirmed. |
| `challenge.declined` | info | `kind` | challenges-witness | The person said no, or the client was revoked while it waited. |
| `witness.evidence.accepted` | info | `evidence_kind` | challenges-witness | A pinned witness produced valid evidence. |
| `witness.evidence.rejected` | warning | `evidence_kind`, `verdict` | challenges-witness | A change on a pinned witness failed an evidence rule. While the house is unsynced a pin cannot be recognised, so `unconfirmed` then counts every entity of a pin's domain that turned on: an upper bound on the presses lost. |
| `witness.source.failed` | error | `error_type`, `evidence_kind` | challenges-witness | A witness source raised while examining a state change: a bug. The event was dropped. |
| `taint.raised` | info | `cause` | admission-limits | A session became tainted, or an ACTUATING call carried no usable claim. Cause `forgotten_taint`: a tainted session of this client was pushed out of the ledger by its per-client cap, so its unknown sessions are presumed tainted for one retention time. Never for `node_hello`, `outbox_ack` or a resource read: those carry no claim by design and name no session. |
| `taint.claim.contradicted` | warning | - | admission-limits | A client claimed a clean session the server holds as tainted. |
| `ratelimit.limited` | warning | `bucket` | admission-limits | A client ran out of tokens. |
| `outbox.queued` | info | `priority`, `tainted`, `ttl_s` | outbox | An announcement was queued. |
| `outbox.delivered` | info | `items`, `tainted` | outbox | A node read its pending announcements. Once per item per process, when a read first hands it over: re-polls and empty polls emit nothing. |
| `outbox.acked` | info | `result` | outbox | A node acknowledged an announcement. |
| `outbox.expired` | info | `items` | outbox | Announcements were dropped unacknowledged: past their expiry, or beyond the depth cap at load. |
| `outbox.store.failed` | error | `error_type`, `operation` | outbox, usecases-reads-node | The durable outbox store failed. The announcement use case reports a bounded enqueue (`put`) or acknowledgement (`discard`) it gave up on (`error_type` `TimeoutError`): the item may then be queued or removed with no audit record. |
| `outbox.store.repaired` | warning | `lines`, `tidied` | composition | At start-up the outbox file had `lines` unreadable lines, or could not be tidied (`tidied` false); the damaged original is kept beside it as `<name>.damaged`. Emitted once after the outbox has loaded, from what the store reports. |
| `audit.write.failed` | error | `error_type`, `kind` | audit-log; and every caller that bounds its wait: executor, admission-limits, usecases-actuation, usecases-reads-node, http-gate | An audit record could not be written. The sink reports a write that FAILED. A caller reports, once, a write it gave up on after its bounded wait (`error_type` `TimeoutError`; the record may still land, a worker thread cannot be cancelled) or an error the port does not declare (its class name); it never repeats the sink's own report. |
| `keys.loaded` | info | `clients`, `serial` | keys | clients.yaml was (re)loaded. |
| `keys.load.failed` | error | `error_type` | keys | A reload failed; the previous document stays in force, so revocations in the file on disk are NOT. On the 5-second poll an identical failure is logged at once and then once an hour; a different failure, a forced reload and a failure after a success always log. |
| `keys.expiring` | warning | `days_left`, `key_owner` | keys | A client's longest-lived key expires within 14 days, or already has. After every load, and at most once a day between loads. |
| `node.hello` | info | `compatible`, `contract_max`, `contract_min`, `node_name`, `node_version` | usecases-reads-node | A node said hello (also its 30 s heartbeat). |
| `reads.answered` | debug | `entities`, `kind`, `source` | usecases-reads-node | A voice read was answered. |
| `operator.read` | info | `redacted`, `rows` | usecases-operator | An operator read was SERVED (status `ok`, `policy_explain` included). `rows` is the number of rows sent; `redacted` the number of values dropped, masked or cut, never the values. |
| `telemetry.export.failed` | warning | `error_type`, `exporter` | telemetry | An exporter failed; telemetry fails open. Logged for the first failed batch of an outage, counted for every one. Also when the facade drops a metric whose label values are not of the declared type, or a NaN. |

### Field and attribute types

A name is not enough: a field called `service` could still be handed an entity id, and one called
`reason` a sentence. So every field and span-attribute NAME also declares what it may hold, in
`telemetry_fields.FIELD_TYPES`, and the recording double refuses anything else. One name has one meaning
wherever it appears, which is why a few list more than one enum. A **token** is a string of at most 64
characters without white space (an exception class name, a rule id, a version): long enough for those,
too strict for a sentence. `None` is always allowed.

| Name | May hold |
|---|---|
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

## 4. Spans

Every unit of work a user would notice is a span. The MCP SDK emits its own server span per JSON-RPC message
(tracer `mcp-python-sdk`, name `tools/call <tool>`); our `tool.call` span nests inside it, so a trace reads
`http.request` > `tools/call act` > `tool.call` > `policy.evaluate` / `executor.execute` > `executor.call` >
`ha.request`. Spans carry the bound context as attributes in addition to the ones below, and their
attribute values are typed by the same table as log fields.

| Span | Attributes | Parent | Emitted by | Covers |
|---|---|---|---|---|
| `http.request` | `mount`, `status_class` | root | http-gate | One HTTP request, from the gate onwards. |
| `tool.call` | `reason`, `status` | the SDK's `tools/call <tool>` server span | mcp-plumbing | One tool call, around the use case. |
| `hook.announce` | `reason`, `status` | `http.request` | routes-config | One announce-hook call. |
| `resolver.resolve` | `matched`, `status` | `tool.call` | house-model-resolver | Selector to entities. |
| `policy.evaluate` | `entity_count`, `outcome`, `reason`, `tier` | `tool.call` | policy-engine | One policy evaluation. |
| `fast_path.plan` | `outcome`, `source` | `tool.call` | fast-path | Recognise and filter candidates. |
| `challenge.wait` | `kind`, `outcome` | `tool.call` | challenges-witness | One long-poll for witness evidence. |
| `executor.execute` | `entity_count`, `executed`, `failed`, `replayed` | `tool.call` | executor | One approved action. |
| `executor.call` | `service`, `status` | `executor.execute` | executor | One entity's service call. |
| `ha.request` | `request`, `result` | whatever is current | ha-link | One request to Home Assistant. |
| `house.sync` | `entities`, `generation`, `result` | root (background) | house-model-resolver | One reload of the mirror. |

## 5. Metrics

Every decision is a counter and every wait is a histogram. Names are Prometheus names; durations are in
seconds; counters end in `_total`. `/metrics` serves them in the Prometheus text format.

| Metric | Type | Unit | Labels (value type) | Emitted by |
|---|---|---|---|---|
| `haso_http_requests_total` | counter | 1 | `mount` (Mount), `status_class` (StatusClass) | http-gate |
| `haso_gate_refusals_total` | counter | 1 | `mount` (Mount), `rule` (GateRule) | http-gate |
| `haso_auth_failures_total` | counter | 1 | `mount` (Mount), `failure` (AuthFailure) | http-gate |
| `haso_tool_calls_total` | counter | 1 | `tool` (EntryPoint), `status` (EnvelopeStatus), `client_kind` (ClientKind) | admission-limits |
| `haso_tool_call_duration_seconds` | histogram | s | `tool` (EntryPoint) | admission-limits |
| `haso_tool_refusals_total` | counter | 1 | `tool` (EntryPoint), `reason` (ReasonCode) | admission-limits |
| `haso_tool_denials_total` | counter | 1 | `mount` (Mount) | mcp-plumbing |
| `haso_confirmation_state_rejections_total` | counter | 1 | `cause` (StateRejection) | mcp-plumbing |
| `haso_policy_decisions_total` | counter | 1 | `tool` (EntryPoint), `tier` (Tier), `outcome` (DecisionOutcome) | policy-engine |
| `haso_policy_evaluate_duration_seconds` | histogram | s | - | policy-engine |
| `haso_never_blocks_total` | counter | 1 | `layer` (PolicyLayer) | policy-engine, ha-facades |
| `haso_resolver_duration_seconds` | histogram | s | - | house-model-resolver |
| `haso_executor_calls_total` | counter | 1 | `service` (HouseService), `status` (CallStatus) | executor |
| `haso_executor_duration_seconds` | histogram | s | - | executor |
| `haso_idempotent_replays_total` | counter | 1 | - | executor |
| `haso_challenges_total` | counter | 1 | `kind` (ConfirmationKind), `event` (ChallengeEvent) | challenges-witness |
| `haso_challenge_wait_seconds` | histogram | s | `kind` (ConfirmationKind), `outcome` (WaitOutcome) | challenges-witness |
| `haso_witness_evidence_total` | counter | 1 | `verdict` (EvidenceVerdict) | challenges-witness |
| `haso_taint_raised_total` | counter | 1 | `cause` (TaintCause) | admission-limits |
| `haso_taint_contradictions_total` | counter | 1 | - | admission-limits |
| `haso_rate_limited_total` | counter | 1 | `bucket` (RateBucket), `client_kind` (ClientKind) | admission-limits |
| `haso_fast_path_total` | counter | 1 | `outcome` (FastPathOutcome) | fast-path |
| `haso_ha_link_up` | gauge | 1 | - | ha-link |
| `haso_ha_reconnects_total` | counter | 1 | `cause` (LinkDownReason) | ha-link |
| `haso_ha_requests_total` | counter | 1 | `request` (HaRequestKind), `result` (RequestResult) | ha-link |
| `haso_ha_request_duration_seconds` | histogram | s | `request` (HaRequestKind) | ha-link |
| `haso_house_entities` | gauge | 1 | - | house-model-resolver |
| `haso_house_snapshot_age_seconds` | gauge | s | - | house-model-resolver |
| `haso_house_syncs_total` | counter | 1 | `result` (SyncResult) | house-model-resolver |
| `haso_outbox_items_total` | counter | 1 | `event` (OutboxEvent) | outbox |
| `haso_outbox_depth` | gauge | 1 | `client_id` (client id) | outbox |
| `haso_audit_records_total` | counter | 1 | `kind` (AuditKind) | audit-log |
| `haso_audit_write_failures_total` | counter | 1 | - | audit-log, and the callers listed for `audit.write.failed` |
| `haso_audit_write_duration_seconds` | histogram | s | - | audit-log |
| `haso_key_days_until_expiry` | gauge | d | `client_id` (client id) | keys |
| `haso_node_hellos_total` | counter | 1 | `client_id` (client id), `compatible` (bool) | usecases-reads-node |
| `haso_telemetry_export_failures_total` | counter | 1 | `exporter` (Exporter) | telemetry |
| `haso_contract_version` | gauge | 1 | - | composition |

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
counts unexpired items only and never exceeds 32.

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

## 7. Who emits what

| Work package | Events | Spans | Metrics |
|---|---|---|---|
| telemetry | `telemetry.export.failed` | - | `haso_telemetry_export_failures_total` |
| ha-link | `ha.link.*`, `ha.request.*`, `ha.event.dropped` | `ha.request` | `haso_ha_*` |
| ha-facades | `ha.voice.blocked` | - | `haso_never_blocks_total{layer="facade"}` |
| executor | `executor.*` | `executor.execute`, `executor.call` | `haso_executor_*`, `haso_idempotent_replays_total` |
| house-model-resolver | `house.*`, `resolver.resolved` | `house.sync`, `resolver.resolve` | `haso_house_*`, `haso_resolver_duration_seconds` |
| policy-rules | - (pure functions) | - | - |
| policy-engine | `policy.decision`, `policy.never.blocked`, `policy.clamped` | `policy.evaluate` | `haso_policy_*`, `haso_never_blocks_total{layer="engine"}` |
| policy-document-reach | `policy.loaded` | - | - |
| fast-path | `fast_path.planned` | `fast_path.plan` | `haso_fast_path_total` |
| challenges-witness | `challenge.*`, `witness.evidence.*`, `witness.source.failed` | `challenge.wait` | `haso_challenges_total`, `haso_challenge_wait_seconds`, `haso_witness_evidence_total` |
| admission-limits | `tool.call.finished`, `taint.raised`, `taint.claim.contradicted`, `ratelimit.limited` | - | `haso_tool_calls_total`, `haso_tool_call_duration_seconds`, `haso_tool_refusals_total`, `haso_taint_*`, `haso_rate_limited_total` |
| audit-log | `audit.write.failed` | - | `haso_audit_*` |
| outbox | `outbox.*` | - | `haso_outbox_*` |
| keys | `keys.*` | - | `haso_key_days_until_expiry` |
| usecases-actuation | - (binds `decision_id`, `challenge_id`) | - | - |
| usecases-reads-node | `node.hello`, `reads.answered` | - | `haso_node_hellos_total` |
| usecases-operator | `operator.read` | - | - |
| mcp-plumbing | `confirmation.state.rejected`; `tool.call.crashed` and `tool.call.denied` (`MountDoor` in `auth.py`, for both servers) | `tool.call` | `haso_confirmation_state_rejections_total`, `haso_tool_denials_total` |
| mcp-servers | `confirmation.requested` | - (each call runs inside `MountDoor`'s `tool.call`) | - |
| http-gate | `http.gate.refused`, `auth.failed`, `auth.backoff` | `http.request` | `haso_http_requests_total`, `haso_gate_refusals_total`, `haso_auth_failures_total` |
| routes-config | `hook.announce`, `config.invalid`, `tool.call.crashed` | `hook.announce` | - |
| composition | `server.started`, `server.stopping`, `config.loaded`, `outbox.store.repaired` | - | `haso_contract_version` |

One name has more than one emitter on purpose. A package that bounds its wait for an audit write (executor,
admission-limits, usecases-actuation, usecases-reads-node, http-gate) emits `audit.write.failed` and counts
`haso_audit_write_failures_total` for a write it gave up on; usecases-reads-node does the same with
`outbox.store.failed` for the queue. Section 3 says when.
