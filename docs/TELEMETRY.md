# Telemetry catalogue (v0.1)

This document lists every log event, span and metric that haso-mcp emits, and nowhere else lists them. The same
catalogue exists as code:

- `haso_house/ports/telemetry.py`: the events and spans;
- `telemetry_metrics.py` and `telemetry_fields.py`: the label vocabularies and field types.

`tests/meta/test_telemetry_doc.py` fails when this file and that code disagree.

To add a name, add it in both places, with a `CHANGELOG.md` line marked **contract**, in this order:

1. Its row here, in section 3, 4 or 5. A row has exactly five cells. Field names are back-quoted, or `-` for none.
   The level word is spelt as the code has it. A `|` inside a cell silently drops the row from what the test reads.
2. `src/haso_house/ports/telemetry.py`: the `LogEvent` member AND its `LOG_EVENTS` entry (`_debug`, `_info`,
   `_warning` or `_error` sets the level), or the `SpanName` member and its `SPANS` entry. A metric goes in
   `src/haso_house/ports/telemetry_metrics.py`.
3. `src/haso_house/ports/telemetry_fields.py`: an `ErrorEvent` member for an error-level event. For a new field
   name, a `FIELD_TYPES` entry, and its row under "Field and attribute types" below.
4. By hand, since no test asks: "Events worth an alert" below.
5. `tests/ports/test_telemetry_catalogue.py` holds the code's side together. In your own test, assert the emission
   with `RecordingTelemetry`.

## 1. How code emits

Code never imports a logging, tracing or metrics library. It receives the `Telemetry` port
(`haso_house/ports/telemetry.py`) through its constructor, and calls six methods:

| Method | Use |
|---|---|
| `event(LogEvent.X, **fields)` | One structured log line. The level comes from the catalogue, not from the caller. An `error`-level event also adds one to `haso_error_events_total`: both implementations do that themselves, so no caller can forget it. |
| `span(SpanName.X, **attributes)` | A context manager around a unit of work. An exception marks the span failed and is re-raised. |
| `count(MetricName.X, amount=1, **labels)` | Add to a counter. |
| `observe(MetricName.X, value, **labels)` | Record one value in a histogram (seconds for durations). |
| `gauge(MetricName.X, value, **labels)` | Set a gauge. |
| `bound(**context)` | Bind context identifiers for the enclosed block. |

Two implementations exist:

- **`haso_house.telemetry.facade`** is the production one: structlog (JSON lines in production, key-value in
  development), OpenTelemetry and Prometheus. It **fails open** and is time-bounded, because telemetry must never
  break the work it observes.
- **`haso_house.testing.RecordingTelemetry`** is the test double, and it is **strict**. It raises
  `TelemetryContractError` for an undeclared field, attribute, label or context key; for a field or label VALUE of
  the wrong type; or for the wrong instrument. Every test uses it, so a slip against this catalogue fails a test
  instead of shipping. If a stage can fail silently, that is a missing test.

## 2. Context identifiers, bound once

Context identifiers say which request, client or decision a line belongs to. These seven are bound with
`Telemetry.bound` where they become known. Every log line and span below that point inherits them, across `await`
and into tasks started from there. They are never passed again as a field or an attribute (a test enforces that).

| Key | Bound by | Where |
|---|---|---|
| `request_id` | `auth.py` | On entering a tool call or a resource read (`MountDoor` in `auth.py`, for every MCP server). Minted by the adapter. |
| `client_id` | `auth.py`, `witness.py`, `usecases/announcements.py` | `MountDoor`'s outermost middleware, from the authenticated key. Never from an argument. `witness.py`: by the witness source and watcher around a press's verdict, from the pin's owner in the client directory (the watcher's task has no request). `usecases/announcements.py`: by the announcement pull around everything it does for ONE listing client (its rate limit, `outbox.queued`, a per-client `announce.dropped`), from the client directory. |
| `client_kind` | `auth.py` | Same place: `voice` or `operator`. |
| `tool` | `auth.py` | By `MountDoor`'s outermost middleware for a `tools/call` that names a catalogued tool, so a refusal before any handler (`confirmation.state.rejected`) names it too; never a name a client invented. With `request_id` for a resource read. |
| `decision_id` | `usecases/actuation.py`, `usecases/operator.py` | Around everything one policy evaluation causes, including execution. |
| `challenge_id` | `challenges.py`, `usecases/actuation.py`, `household/asking.py` | By the challenge book around its own `challenge.minted` and `challenge.expired` (the id exists only then); by the use case around the minted audit record and every retry round of that challenge; by the book again around its verdict on a press it judged against a pending WITNESS challenge (`witness.evidence.accepted`, and `witness.evidence.rejected` with `outside_window`), because the watcher knows whose press it was and never which challenge it answers. |
| `ha_connection_id` | `ha/link.py` | Around each connection's receive loop AND inside every `ask()`: a request runs in its caller's task, which never saw the connection being made. |

`challenge.expired` and `outbox.expired` are housekeeping lines. They are written outside any request's context, so
they never borrow the identifiers of the caller that happened to find them.

Metrics do not inherit log context. So the identifiers that matter for aggregation (`tool`, `client_kind`) appear on
metrics as explicit labels. No metric names a client: `/metrics` needs no key, so it says what happened and never
WHO did it. Which client did something is in the log, where it is bound as `client_id`.

## 3. Log events

Each row is one event. Levels follow `docs/ENGINEERING.md` section 6 (`debug`, `info`, `warning`, `error`). An event
has exactly one level; if two are needed, there are two events. "Emitted by" names the module, under
`src/haso_house/` or `src/haso_mcp/`.

| Event | Level | Fields | Emitted by | Meaning |
|---|---|---|---|---|
| `server.started` | info | `contract`, `mode`, `mounts`, `version` | `app/container.py` | The server accepted its configuration and is serving. |
| `server.stopping` | info | - | `app/container.py` | Shutdown began; background tasks are being cancelled in order. |
| `server.service.crashed` | error | `error_type`, `task`, `where` | `app/container.py` | A background service ended on its own (`task` is its task name, `error_type` the exception's class, or `Returned`; `where` is the code location it rose from, absent when it returned). The app is shut down and `run()` raises, so the process supervisor restarts the server. |
| `config.loaded` | info | `clients_serial`, `mode`, `policy_serial` | `app/container.py` | Settings, policy.yaml and clients.yaml were validated. |
| `config.invalid` | error | `error_type`, `source` | `config/loader.py` | A configuration source failed validation; the process exits. |
| `http.gate.refused` | warning | `mount`, `rule` | `gate.py` | The pre-authentication gate turned a request away (`method`: anything but a POST on a mount), or closed a connection that is not HTTP (`not_http`). |
| `auth.failed` | warning | `failure`, `mount` | `auth_journal.py` | A request was answered 401 or 403; `failure` says which of the five reasons. |
| `http.request.rejected` | warning | `http_status`, `mount` | `gate.py` | The application answered 4xx and it was no authentication failure: a protocol refusal of the MCP SDK (400 for a body or an `MCP-Protocol-Version` it cannot read, 405, 406) or a path nobody serves (404). Never beside `auth.failed` or `http.gate.refused`, never for a 5xx (each has its own line). |
| `auth.backoff` | warning | `mount`, `seconds` | `gate.py` | Repeated requests without a valid key from one peer started a back-off. |
| `tool.call.finished` | info | `contract`, `dry_run`, `duration_ms`, `reason`, `replayed`, `status` | `usecases/admission.py` | A tool call or a resource read was answered (any status). `dry_run` true: it was a dry run and nothing ran, whatever the status says. `replayed` true: the answer is one already given (`detail.replayed`); when it came from the answer memory no `policy.*`, `challenge.*` or `executor.*` line belongs to this call. |
| `tool.call.crashed` | error | `error_type`, `where` | `auth.py` | An exception escaped a use case: a bug. `where` is the code location it rose from. |
| `tool.call.abandoned` | info | - | `auth.py` | The call was cancelled before it was answered: the caller hung up, or the server is stopping. No `tool.call.finished` and no `tool_call` audit record follow (`docs/CONTRACTS.md` section 9). |
| `tool.call.denied` | warning | `mount` | `auth.py` | A key called a tool its scopes do not open; answered "unknown tool". |
| `confirmation.requested` | info | `kind` | `voice_server.py`, `household_server.py` | A confirmation round was sent to the client. |
| `confirmation.state.rejected` | warning | `cause` | `confirmation.py` | An echoed confirmation state was rejected before any use case ran. |
| `ha.link.connecting` | debug | `attempt`, `mode` | `ha/link.py` | A connection attempt started. |
| `ha.link.up` | info | `attempt`, `ha_version` | `ha/link.py` | Authenticated and resubscribed. |
| `ha.link.down` | warning | `cause`, `retry_in_s` | `ha/link.py` | The connection was lost; a retry is scheduled. Never the server's own shutdown: that is `ha.link.closed`. |
| `ha.link.closed` | info | - | `ha/link.py` | The link was stopped by the server (shutdown, or a command such as `lint` has its answer); nothing is retried. It is the link's last line wherever the stop landed: connected, still connecting, or waiting to retry after an `ha.link.down`. |
| `ha.link.auth_rejected` | error | `mode` | `ha/link.py` | Home Assistant refused the credential. |
| `ha.link.cleartext` | warning | - | `app/container.py` | Once at start-up, only where `ha_allow_cleartext` let it start: `ha_url` is `ws://` to a host other than this machine, so the long-lived token crosses the network unencrypted on every connect. |
| `ha.credential.admin` | warning | `is_admin`, `is_owner` | `ha/link.py` | Once per process, `standalone` mode: Home Assistant says the token belongs to an administrator (or the owner), so the token also reaches Home Assistant's users, settings and restart. Use a dedicated NON-admin user (`README.md`), which keeps the token away from those and limits no device; only the operator tool `system_log` needs more. The two booleans are all that is read of the answer, each by itself (a missing one reads as false): never the user's name or id. A Home Assistant that refuses or does not know the question, or an ordinary user, logs nothing. |
| `ha.credential.supervisor` | info | - | `ha/link.py` | Once per process, `supervisor` mode: the Supervisor token is admin-equivalent by nature. Nothing is asked. |
| `ha.request.failed` | warning | `error_code`, `request` | `ha/link.py` | Home Assistant answered a request with an error, or the codec refused it (`codec_refused_request`: nothing was sent) or could not read the reply (`undecodable_reply`). |
| `ha.request.timed_out` | warning | `request`, `timeout_s` | `ha/link.py` | A request got no reply in the time its caller allowed. |
| `ha.event.dropped` | warning | `error_type` | `ha/link.py` | An event frame could not be decoded, or a listener raised on it (`error_type` is then the exception's class). |
| `ha.voice.blocked` | error | `rule_id`, `service` | `ha/facades.py` | The facade's own re-check fired: the engine let something through. `rule_id` is a NEVER rule id, or `unknown_target`, `unaudited_script`, `unaudited_scene`, `scene_changed`, `unaudited_target`, or `malformed_call` (a call that breaks its own invariants). |
| `house.sync.finished` | info | `areas`, `duration_ms`, `entities`, `generation`, `unreadable` | `house_model.py` | Registries and states were reloaded. `unreadable` counts the entities that were left out: Home Assistant gave no readable `unique_id` for them, or a device that is not in its list. |
| `house.sync.failed` | error | `error_type` | `house_model.py` | A reload failed; the mirror stays unsynced. |
| `house.sync.starved` | warning | `consecutive` | `house_model.py` | Three loads in a row were superseded: the registries change faster than a load completes. Said once per starvation; the count starts again after a load that was served or that failed by itself. |
| `house.unsynced` | warning | `cause` | `house_model.py` | The mirror stopped serving snapshots. |
| `resolver.resolved` | debug | `matched`, `status` | `resolver.py` | A selector was resolved. |
| `policy.loaded` | info | `clamps`, `never_rules`, `routines`, `serial` | `policy/document.py` | A policy document was parsed. |
| `policy.decision` | info | `confirmed`, `dry_run`, `entity_count`, `outcome`, `policy_serial`, `reason`, `tier` | `policy/engine.py` | The engine decided on a proposed action. `dry_run` says that nothing will run whatever was decided; no rule reads it. |
| `policy.never.blocked` | warning | `entity_count`, `rule_id` | `policy/engine.py` | A target matched the NEVER list (also when the refusal names another reason). |
| `policy.clamped` | info | `clamp_id` | `policy/engine.py` | A clamp changed a requested value. |
| `executor.finished` | info | `duration_ms`, `executed`, `failed`, `replayed`, `services` | `executor.py` | An approved action ran. |
| `executor.call.failed` | warning | `error_code`, `service`, `status` | `executor.py` | One entity's service call did not succeed. `error_code` `entity_unavailable`: the target's device is `unavailable`, so nothing was sent for it. |
| `executor.idempotency.conflict` | warning | - | `executor.py`, `usecases/answers.py` | A key was reused with other arguments: found by the answer memory ahead of policy, or by the executor. |
| `executor.forged_approval` | error | - | `executor.py` | An action not covered by the executor's seal was refused. |
| `fast_path.planned` | info | `candidates`, `intent`, `kept`, `outcome`, `retry`, `source` | `fast_path/planner.py`, `usecases/named_plans.py` | The fast path planned or missed a sentence. `retry` says whether Home Assistant was asked a second time, with the words of an English sentence it did not recognise made singular ("the lounge lamps" as "the lounge lamp"), and whether that second answer was the one planned from (`used`) or the first miss stood (`missed`: not recognised either, or its plan was not one the plural may mean, `docs/CONTRACTS.md` `handle_utterance`); `source`, `intent` and `candidates` are of the answer planned from. Outcome `routine`: the WHOLE sentence named a routine of policy.yaml, so the call is that routine's `run_routine` from here on (its metrics, its decision and its audit records say `run_routine`; the log context keeps the tool the node called), and Home Assistant was not asked: `source` `none`, no `intent`, `candidates` and `kept` 0, `retry` `not_asked`, and no `fast_path.plan` span. Which routine is not logged. Outcome `scene`: the WHOLE sentence named an agent scene the caller may see, and is planned as that scene's run, still as `handle_utterance`; Home Assistant was not asked, as for a routine. Which scene is not logged. Neither sentence is ever logged. |
| `undo.remembered` | info | `entity_count`, `outcome` | `usecases/undo.py` | What the undo memory made of a run that just ended, which is what a later `undo` of that client answers from. `entity_count` is how many entities the run found in another state than the one asked for (0 where that is not known); never an id. `remembered`: an `undo` would put those back. `unchanged`: every target was as asked already, so there is `nothing_to_undo`, or, when it repeats an action that was never answered, what that one changed. `not_undoable`: the action kind has no row in the undo table, or a target's state did not tell; or a scene was saved, or something was written on the household mount, which is no run but has no inverse either. `mixed_states`: the targets were in different states before, so no single inverse exists (`not_undoable` too). `undone`: the run was an `undo`, and the action it reversed cannot be undone again. `forgotten`: the caller hung up while its run went on, so there is `nothing_to_undo` until that run ends, which logs a line of its own. A replay, a run in which nothing can have changed, and one that ended after a NEWER action of that client did, log nothing. |
| `muting.remembered` | info | `entity_count`, `outcome` | `usecases/muting.py` | What the memory of volumes made of a run that sent a volume to players that cannot mute (`docs/CONTRACTS.md` section 3.1, `act`): what a later `unmute` of them sets back. One line per outcome the run had; `entity_count` is how many players had it, never an id. `kept`: a `mute` kept the volume each had just before. `already_muted`: a `mute` found them at 0 already, so the volume kept before stays. `no_volume`: a `mute` found no volume in the mirror (a player in standby says none), so none is kept and what was kept is forgotten. `forgotten`: another volume this server sent them (an `unmute`, a `set_volume`, an `undo`) forgot what was kept. `dropped`: 64 players were kept already, so the one muted longest ago was dropped. A replay, a dry run and a player that can mute log nothing; a restart forgets every volume and logs nothing. |
| `challenge.minted` | info | `entity_count`, `kind`, `ttl_s` | `challenges.py` | A confirmation challenge was opened. |
| `challenge.superseded` | info | `kind` | `challenges.py` | A newer request cancelled a pending challenge. |
| `challenge.refused` | warning | `reason` | `challenges.py` | A retry was refused (unknown, expired, mismatch, rounds). |
| `challenge.consumed` | info | `kind`, `rounds`, `waited_ms` | `challenges.py` | A challenge was confirmed and closed. |
| `challenge.expired` | info | `kind`, `rounds` | `challenges.py` | A challenge reached its deadline unconfirmed. |
| `challenge.declined` | info | `kind` | `challenges.py` | The person said no, or the client was revoked while it waited. |
| `witness.evidence.accepted` | info | `evidence_kind` | `challenges.py` | A pinned witness produced valid evidence. |
| `witness.evidence.rejected` | warning | `evidence_kind`, `verdict` | `challenges.py`, `witness.py` | A change on a pinned witness failed an evidence rule. While the house is unsynced a pin cannot be recognised, so `unconfirmed` then counts every entity of a pin's domain that turned on: an upper bound on the presses lost. |
| `witness.source.failed` | error | `error_type`, `evidence_kind` | `witness.py` | A witness source raised while examining a state change: a bug. The event was dropped. |
| `taint.raised` | info | `cause` | `taint.py` | A session became tainted, or an ACTUATING call carried no usable claim. Cause `household_read`: the server answered a household read in that session (never while household.yaml says `reads_taint: false`). Cause `forgotten_taint`: a tainted session of this client was pushed out of the ledger by its per-client cap, so its unknown sessions are presumed tainted for one retention time. Never for `node_hello`, `outbox_ack` or a resource read: those carry no claim by design and name no session. |
| `taint.claim.contradicted` | warning | - | `taint.py` | A client claimed a clean session the server holds as tainted. |
| `ratelimit.limited` | warning | `bucket` | `ratelimit.py` | A client ran out of tokens. Bucket `announce`: its `announce_from` helpers said more in a minute than `announce_per_minute` allows. |
| `announce.pulled` | info | `clients`, `length` | `usecases/announcements.py` | A listed text helper said something new. `clients`: for how many listing clients it was queued (each has its own `outbox.queued`, with priority and taint); `length`: its characters once flattened to one line. Never the text, never the helper's entity id: that is in the `announcement` audit record. |
| `announce.dropped` | info | `reason` | `usecases/announcements.py` | A change of a text helper queued nothing (`AnnounceOutcome`). Once per change, with no client bound: `empty` (cleared, which is how an automation re-arms a sentence, or `unknown` / `unavailable`), `baseline` (the helper has only just appeared), `duplicate` (the same text again), `house_not_synced` (the mirror was loading, and takes the value as its baseline; an upper bound, since no helper can be recognised then), `backlog_full`. Once per listing client, bound as `client_id`: `rate_limited`, `outbox_full`, `store_failed`. |
| `outbox.queued` | info | `priority`, `tainted`, `ttl_s` | `outbox.py` | An announcement was queued. |
| `outbox.delivered` | info | `items`, `tainted` | `outbox.py` | A node read its pending announcements. Once per item per process, when a read first hands it over: re-polls and empty polls emit nothing. |
| `outbox.acked` | info | `result` | `outbox.py` | A node acknowledged an announcement. |
| `outbox.expired` | info | `items` | `outbox.py` | Announcements were dropped unacknowledged: past their expiry, or beyond the depth cap at load. |
| `outbox.store.failed` | error | `error_type`, `operation` | `outbox.py`, `usecases/announcements.py` | The durable outbox store failed. The announcement pull and the acknowledgement report a bounded enqueue (`put`) or removal (`discard`) they gave up on (`error_type` `TimeoutError`): the item may then be queued or removed with no audit record. |
| `outbox.store.repaired` | warning | `lines`, `tidied` | `app/container.py` | At start-up the outbox file had `lines` unreadable lines, or could not be tidied (`tidied` false); the damaged original is kept beside it as `<name>.damaged`. Emitted once after the outbox has loaded, from what the store reports. |
| `audit.write.failed` | error | `error_type`, `kind` | `audit.py` and every caller of `record_within` | An audit record could not be written. The sink reports a write that FAILED. A caller reports, once, a write it gave up on after its bounded wait (`error_type` `TimeoutError`; the record may still land, a worker thread cannot be cancelled) or an error the port does not declare (its class name); it never repeats the sink's own report. |
| `audit.history.dropped` | warning | `age_s` | `audit.py` | Rotation deleted the oldest audit file. `age_s` is how long ago its newest record was written: how far back the trail still reaches. |
| `audit.words.forgotten` | info | `lines` | `app/words.py` | `audit_text_days`: what was said was taken out of this many records that had become older than that. At the start and once a day, when there were any. |
| `audit.words.failed` | error | `error_type` | `app/words.py` | The pass of `audit_text_days` could not read or rewrite the audit log: older words are still in it. It is tried again a day later, and at a restart. |
| `keys.loaded` | info | `all_area_clients`, `clients`, `serial` | `keys/registry.py` | clients.yaml was (re)loaded. `all_area_clients` counts the clients whose `key_alone` or `witness_scope` says `areas: all`: above zero, read `haso-mcp reach`. |
| `keys.load.failed` | error | `error_type` | `keys/registry.py` | A reload failed; the previous document stays in force, so revocations in the file on disk are NOT. On the 5-second poll an identical failure is logged at once and then once an hour; a different failure, a forced reload and a failure after a success always log. |
| `keys.expiring` | warning | `days_left`, `key_owner` | `keys/registry.py` | The longest-lived key of a client that is not suspended expires within 14 days, or already has. After every load, and at most once a day between loads. |
| `keys.taken_out` | info | `key_owner`, `serial` | `keys/registry.py` | A key of this client was in the last clients.yaml and is not in this one (`serial`). From now on no file gives it back. One line per client: it is how an owner sees that a revocation took effect. |
| `keys.kept_out` | error | `key_owner`, `serial` | `keys/registry.py` | clients.yaml names, for this client, a key that an earlier file took out. The file is in force without it. It is an older copy put back, or a found phone given its old key. At every load while it lasts. |
| `keys.kept_suspended` | error | `key_owner`, `serial` | `keys/registry.py` | clients.yaml no longer suspends this client, but its `serial` is not higher than that of the file that did. The client stays suspended. At every load while it lasts. |
| `keys.memory.failed` | error | `error_type`, `operation` | `keys/registry.py` | `client_keys.json` in `data_dir` could not be read (`load`) or written (`put`). clients.yaml is in force all the same, by what this process saw; what it took out may be forgotten at the next restart. |
| `node.hello` | info | `compatible`, `contract_max`, `contract_min`, `node_name`, `node_version` | `usecases/announcements.py` | A node said hello (also its 30 s heartbeat). |
| `reads.answered` | debug | `entities`, `kind`, `source` | `usecases/reads.py` | A voice read was answered: `find`, `query`, or a read of `house://map/self` or `house://vocabulary`, whose `entities` is how many the key may read. Never a name or a line of either. |
| `operator.read` | info | `redacted`, `rows`, `transcripts` | `usecases/operator.py` | An operator read was SERVED (status `ok`, `policy_explain` included). `rows` is the number of rows sent; `redacted` the number of values dropped, masked, cut or withheld, never the values. `transcripts` true: what somebody SAID (the `text` of an audit record) left the server in this result, which only `audit_tail` for a key with the scope `operator:transcripts` can do; the bound `client_id` says whose key. |
| `household.agenda.read` | info | `items`, `unresolved` | `household/service.py` | `agenda` was served; `items` is the number of events, never a title. `unresolved` above 0: that many listed calendars name no entity any more (run `haso-mcp lint`); when NONE resolves the call is `unavailable / house_unavailable` instead. |
| `household.notes.searched` | info | `items`, `truncated`, `unreadable` | `household/service.py` | `notes_search` ran; `items` is the number of hits, never the query. `truncated` true: a scan cap (2,000 files, 20 MB) cut the search short, so the oldest stored mail was not looked at, or some file or folder could not be opened; a miss may then be no miss. `unreadable` above 0: that many files and folders cannot be read, as a rule because they are another user's (copied in with `sudo`): `chown` them. Never which. |
| `household.notes.read` | info | `source` | `household/service.py` | One note was served; `source` is its provenance (`voice`, `email`, `file`), never its id or body. |
| `household.notes.appended` | info | - | `household/service.py` | One line was added to the voice inbox. The words are in the audit trail only. |
| `household.todo.read` | info | `items`, `truncated` | `household/todo.py` | `todo_list` was served; `items` is the number of open items answered, never a summary or the list's name. `truncated` true: the list holds more than fifty open items and the rest was left out. |
| `household.todo.added` | info | - | `household/todo.py` | One item was added to a to-do list. The list's name and the words are in the audit trail only. |
| `household.todo.completed` | info | - | `household/todo.py` | `todo_done` found exactly one open item and marked it completed: one event an item. An item that none or several match changes nothing. When that is all of the call it shows as `tool.call.finished` with `status=miss`, `reason=no_match`, else with `status=partial`. |
| `household.phone.sent` | info | - | `household/phones.py` | Home Assistant took one note for a listed person's phone. Never the words, the title, the destination, the link, the person or the phone's action, here or in the audit trail. A note that could not be sent shows as `tool.call.finished` with its `status` and `reason`, and an action Home Assistant does not know as `ha.request.failed` with `error_code=not_found`. |
| `household.notes.shared_directory` | warning | - | `app/container.py` | Once at start-up of `serve`: the mode of `notes.directory` lets its group or others write. Whoever can write there can put text in front of the language model and change what was dictated. Never a reason to refuse the start (a shared folder may be meant), and never the path; `haso-mcp lint` says the same to a person. `chmod go-w` the directory unless it is meant. |
| `household.mail.ingested` | info | - | `household/mail.py` | One message passed every acceptance rule and was stored as an untrusted note. |
| `household.mail.rejected` | warning | `reason` | `household/mail.py` | One message was moved to the rejected folder; `reason` is a `MailVerdict`. Nothing of it is stored or logged. |
| `scenes.loaded` | info | `items` | `usecases/agent_scenes.py` | The agent scenes file was read: when the server starts, and whenever it changed on disk since (a scene deleted from the command line). `items` is how many scenes are in force; never a name. Nothing is said for a file that did not change, nor after the server's own save (that is `scenes.saved`). |
| `scenes.saved` | info | `entity_count`, `replaced` | `usecases/scene_saving.py` | `save_scene` kept a scene, after the person's yes: `entity_count` lights, `replaced` true when it took the place of a scene of the same name. Never the name or the area: the `scene / saved` audit record holds the id. |
| `scenes.store.failed` | error | `error_type`, `operation` | `usecases/agent_scenes.py` | The agent scenes file could not be read (`load`) or written (`put`): `error_type` `SceneStoreError` (the disk refused, or the file is no scenes file: damaged, or edited by hand) or `TimeoutError` (not within 5 s). A save answers `store_unavailable` and keeps nothing; a poll keeps the scenes in force and says so once, when it starts to fail. |
| `household.mail.poll_failed` | warning | `error_type`, `retry_in_s` | `household/mail.py` | A poll failed. `error_type` is the cause and never the server's words: the library error's class (`error`: the log-in was refused; `gaierror`, `TimeoutError`: the network; `SSLCertVerificationError`: TLS; `UnicodeEncodeError`: a folder name, a log-in or a host that is not ASCII), `refused_<COMMAND>` for a command the mailbox refused (`refused_COPY`: the rejected folder is missing), or `NotesError` for the notes folder. Retried with a doubling delay, one hour at most. |
| `telemetry.export.failed` | warning | `error_type`, `exporter` | `telemetry/facade.py`, `telemetry/logging.py` | An exporter failed; telemetry fails open. Logged for the first failed batch of an outage, counted for every one. Also when the facade drops a metric whose label values are not of the declared type, or a NaN. A library log record that cannot be formatted is logged from `telemetry/logging.py`, not counted. |
| `household.speech.started` | info | - | `household/speech.py` | `say_in_room` started the owner's speech script for one of the rooms household.yaml names. It is not waited for, so it says the house was asked, never that anybody heard. Neither the room nor the words are in any log line or audit record. A start Home Assistant refused shows as `tool.call.finished` with `status=unavailable`. |

### Field and attribute types

A name is not enough: a field called `service` could still be handed an entity id, and one called `reason` a
sentence. So every field and span-attribute NAME also declares what it may hold, in `telemetry_fields.FIELD_TYPES`.
The recording double refuses anything else.

- One name has one meaning wherever it appears. That is why a few names list more than one enum.
- A **token** is a string of at most 64 characters without white space (an exception class name, a rule id, a
  version). That is long enough for those, and too strict for a sentence.
- `None` is always allowed.

| Name | May hold |
|---|---|
| `age_s` | number |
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
| `dry_run` | boolean |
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
| `http_status` | integer |
| `intent` | token |
| `is_admin` | boolean |
| `is_owner` | boolean |
| `items` | integer |
| `kept` | integer |
| `length` | integer |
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
| `outcome` | `DecisionOutcome` or `FastPathOutcome` or `WaitOutcome` or `UndoOutcome` or `MutingOutcome` |
| `policy_serial` | integer |
| `priority` | `OutboxPriority` |
| `reason` | `ReasonCode` or `MailVerdict` or `AnnounceOutcome` |
| `redacted` | integer |
| `replaced` | boolean |
| `replayed` | boolean |
| `request` | `HaRequestKind` |
| `result` | `AckResult` or `RequestResult` or `SyncResult` |
| `retry_in_s` | number |
| `rounds` | integer |
| `routines` | integer |
| `rows` | integer |
| `retry` | `FastPathRetry` |
| `rule` | `GateRule` |
| `rule_id` | token |
| `seconds` | number |
| `serial` | integer |
| `service` | `HouseService` |
| `services` | list of tokens |
| `source` | `ConfigSource` or `RecognitionSource` or `ReadSource` or `NoteSource` |
| `status` | `EnvelopeStatus` or `CallStatus` or `ResolutionStatus` |
| `status_class` | `StatusClass` |
| `tainted` | boolean |
| `task` | token |
| `tidied` | boolean |
| `tier` | `Tier` |
| `timeout_s` | number |
| `transcripts` | boolean |
| `truncated` | boolean |
| `ttl_s` | number |
| `unreadable` | integer |
| `unresolved` | integer |
| `verdict` | `EvidenceVerdict` |
| `version` | token |
| `waited_ms` | number |
| `where` | token |

What some of these names hold:

- `error_type` is an exception class name. It is never a message.
- `error_code` is Home Assistant's short error code, or one of this server's own (`codec_refused_request`,
  `undecodable_reply`, `entity_unavailable`). It is never a message.
- `where` is `module:function:line`: the innermost frame of this project's own code that the exception passed
  through (of any code when none was ours), cut to a token. It is a location, never a value.
- `rule_id` and `clamp_id` are the stable ids from the NEVER list and from policy.yaml.
- `services` and `mounts` list dotted service names and mount names.
- `intent` is a Home Assistant intent name.
- `node_name` and `node_version` are the only client-supplied strings that are logged. `NodeManifest` restricts them
  to letters, digits and `._+-`.
- `key_owner` is a client id.

### Events worth an alert

These events deserve a page or a look when they appear.

| Event | Why |
|---|---|
| `ha.voice.blocked`, `executor.forged_approval` | Should be impossible. The two independent checks disagree, or something tried to run an approval no policy engine minted. |
| `policy.never.blocked` | Somebody asked for a lock, an alarm or the server rack. Expected to be rare. |
| `witness.evidence.rejected` with verdict `not_local` | A forged (REMOTE origin) confirmation was attempted. |
| `witness.source.failed` | A bug in a witness source: presses are being lost. |
| `taint.claim.contradicted` | A client says its session is clean while the server knows it delivered untrusted text into it: a confused or a lying node. |
| `confirmation.state.rejected` | A confirmation state was forged, swapped between tools or clients, or replayed after its seal expired. |
| `auth.backoff`, `http.gate.refused`, `auth.failed` with `expired_key` or `suspended` | Something is probing the server, a tunnel or a proxy leads straight to it (`rule` `proxy_header`: it must lead to Home Assistant), or a revoked node is still running. |
| `audit.write.failed` | Actuation may be failing closed (`audit_unavailable`): look at `kind` and `error_type`. |
| `audit.history.dropped` with a small `age_s` | Days where you sized `audit_keep_files` for months: something is writing the history out, and with it what it did earlier. `haso-mcp insights` shows which client (`docs/RUNBOOK.md` section 7). |
| `ha.link.auth_rejected` | The Home Assistant credential stopped working. |
| `server.service.crashed` | A bug: a background service ended on its own and the server stopped to be restarted. |
| `house.sync.starved` | Every tool answers `unavailable` while Home Assistant is up: something changes the registries faster than a load completes. |
| `tool.call.crashed` | A bug. The client is answered `isError` over HTTP 200 and the call never reaches `haso_tool_calls_total`, so this is the only signal. |
| `audit.words.failed` | What people said is kept longer than `audit_text_days` says. The cause is a disk that is full, or a file that is not the server's (`docs/RUNBOOK.md` section 3). |
| `keys.load.failed` | A revocation written to clients.yaml is NOT in force. |
| `keys.kept_out`, `keys.kept_suspended` | An older clients.yaml was put back or pushed over the newer one. What it would have revived stays out; look for what else it undid (`docs/RUNBOOK.md` section 2). |
| `keys.memory.failed` | A key that is taken out now may come back with an older file after a restart. |
| `outbox.store.failed` | Announcements are not durable, or are being lost. |
| `scenes.store.failed` | Agent scenes cannot be saved, or a deletion on the command line is not taken in: look at the scenes file in `data_dir` (`docs/RUNBOOK.md` section 13). |

Every `error`-level event is counted in `haso_error_events_total{event}`. So each row above that is an error can page
from `/metrics` without a log pipeline (section 5 has the rules).

## 4. Spans

Every unit of work a user would notice is a span. The MCP SDK emits its own server span per JSON-RPC message (tracer
`mcp-python-sdk`, name `tools/call <tool>`). Our `tool.call` span nests inside it, so a trace reads `http.request` >
`tools/call act` > `tool.call` > `policy.evaluate` / `executor.execute` > `executor.call` > `ha.request`. Spans carry
the bound context as attributes, in addition to the ones below. Their attribute values are typed by the same table
as log fields.

| Span | Attributes | Parent | Emitted by | Covers |
|---|---|---|---|---|
| `http.request` | `mount`, `status_class` | root | `gate.py` | One HTTP request, from the gate onwards. |
| `tool.call` | `reason`, `status` | the SDK's `tools/call <tool>` server span | `auth.py` | One tool call, around the use case. |
| `resolver.resolve` | `matched`, `status` | `tool.call` | `resolver.py` | Selector to entities. |
| `policy.evaluate` | `entity_count`, `outcome`, `reason`, `tier` | `tool.call` | `policy/engine.py` | One policy evaluation. |
| `fast_path.plan` | `outcome`, `source` | `tool.call` | `fast_path/planner.py` | Recognise and filter candidates. |
| `challenge.wait` | `kind`, `outcome` | `tool.call` | `challenges.py` | One long-poll for witness evidence. |
| `executor.execute` | `entity_count`, `executed`, `failed`, `replayed` | `tool.call` | `executor.py` | One approved action. |
| `executor.call` | `service`, `status` | `executor.execute` | `executor.py` | One entity's service call. |
| `ha.request` | `request`, `result` | whatever is current | `ha/link.py` | One request to Home Assistant. |
| `house.sync` | `entities`, `generation`, `result` | root (background) | `house_model.py` | One reload of the mirror. |
| `household.mail.poll` | `candidates`, `kept` | root (background) | `household/mail.py` | One poll of the mailbox: unseen messages judged and filed, and how many became notes; a poll that fails midway still reports the ones before the failure. The household tools are covered by `tool.call`. |

## 5. Metrics

Every decision is a counter, and every wait is a histogram. Names are Prometheus names. Durations are in seconds.
Counters end in `_total`. `/metrics` serves them in the Prometheus text format.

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
| `haso_policy_decisions_total` | counter | 1 | `tool` (EntryPoint), `tier` (Tier), `outcome` (DecisionOutcome), `dry_run` (bool) | `policy/engine.py` |
| `haso_policy_evaluate_duration_seconds` | histogram | s | - | `policy/engine.py` |
| `haso_never_blocks_total` | counter | 1 | `layer` (PolicyLayer) | `ha/facades.py`, `policy/engine.py` |
| `haso_resolver_duration_seconds` | histogram | s | - | `resolver.py` |
| `haso_executor_calls_total` | counter | 1 | `service` (HouseService), `status` (CallStatus) | `executor.py` |
| `haso_executor_duration_seconds` | histogram | s | - | `executor.py` |
| `haso_idempotent_replays_total` | counter | 1 | - | `executor.py`, `usecases/answers.py` |
| `haso_taint_raised_total` | counter | 1 | `cause` (TaintCause) | `taint.py` |
| `haso_taint_contradictions_total` | counter | 1 | - | `taint.py` |
| `haso_rate_limited_total` | counter | 1 | `bucket` (RateBucket), `client_kind` (ClientKind) | `ratelimit.py` |
| `haso_fast_path_total` | counter | 1 | `outcome` (FastPathOutcome) | `fast_path/planner.py`, `usecases/named_plans.py` |
| `haso_ha_link_up` | gauge | 1 | - | `ha/link.py` |
| `haso_ha_reconnects_total` | counter | 1 | `cause` (LinkDownReason) | `ha/link.py` |
| `haso_ha_requests_total` | counter | 1 | `request` (HaRequestKind), `result` (RequestResult) | `ha/link.py` |
| `haso_ha_request_duration_seconds` | histogram | s | `request` (HaRequestKind) | `ha/link.py` |
| `haso_house_entities` | gauge | 1 | - | `house_model.py` |
| `haso_house_snapshot_age_seconds` | gauge | s | - | `house_model.py` |
| `haso_house_syncs_total` | counter | 1 | `result` (SyncResult) | `house_model.py` |
| `haso_announcements_pulled_total` | counter | 1 | `outcome` (AnnounceOutcome) | `usecases/announcements.py` |
| `haso_outbox_items_total` | counter | 1 | `event` (OutboxEvent) | `outbox.py` |
| `haso_outbox_depth` | gauge | 1 | - | `outbox.py` |
| `haso_audit_records_total` | counter | 1 | `kind` (AuditKind) | `audit.py` |
| `haso_audit_write_failures_total` | counter | 1 | - | `audit.py` and every caller of `record_within` |
| `haso_audit_write_duration_seconds` | histogram | s | - | `audit.py` |
| `haso_key_days_until_expiry` | gauge | d | - | `keys/registry.py` |
| `haso_node_hellos_total` | counter | 1 | `compatible` (bool) | `usecases/announcements.py` |
| `haso_household_mail_total` | counter | 1 | `verdict` (MailVerdict) | `household/mail.py` |
| `haso_household_mail_poll_failures_total` | counter | 1 | - | `household/mail.py` |
| `haso_telemetry_export_failures_total` | counter | 1 | `exporter` (Exporter) | `telemetry/facade.py` |
| `haso_error_events_total` | counter | 1 | `event` (ErrorEvent) | `telemetry/facade.py` |
| `haso_contract_version` | gauge | 1 | - | `app/container.py` |

### Label cardinality is bounded by construction

A label value is a member of a closed enum or a bool, and nothing else can be one:

- the catalogue declares each label's **type**;
- `MetricSpec` refuses any other type;
- the recording double refuses a value of the wrong type.

So an entity id, an area, a client's name, a routine name, a sentence or an error message has no way to become a
label. A test asserts that no metric can exceed 1,200 series in the worst case. The widest is refusals by tool and
reason, a product nobody sees in full.

How two kinds of value are exported:

- A `None` label value is exported as `none`. Examples: the tier of a request refused before it was placed in one,
  and of one that was not refused; `haso_http_requests_total{status_class="none"}`, which counts requests that ended
  without any answer, a caller that hung up among them.
- A `HouseService` is exported as its dotted name (`light.turn_on`), the spelling of `services` and of the audit
  record.

### Notes on single metrics

- `haso_tool_calls_total` counts dry runs like any other call: they are admitted, charged and answered.
  `haso_policy_decisions_total{dry_run="true"}` says how many of the decisions ran nothing.
  `haso_executor_calls_total` counts only what really reached the house.
- A decision that its caller hears as "there is no such thing" (`out_of_scope`, `unknown_routine`) is logged and is
  not on the page: `haso_policy_decisions_total`, `haso_policy_evaluate_duration_seconds` and
  `haso_never_blocks_total` leave it out. What does not exist is never decided about, so a count here would tell a
  key which things exist beyond its reach, and which of them are locks.
- `haso_fast_path_total` counts every miss, and every plan with a target beyond the caller's reach, under
  `not_recognised`, for the same reason: all of them are answered alike. `fast_path.planned` has the true `outcome`.
- `haso_house_syncs_total{result="superseded"}` counts loads that the house or the connection overtook. They are
  dropped, and the load that follows reports `ok` or `failed`.
- `haso_house_snapshot_age_seconds` is the age of the last COMPLETE load, served or not. It is written when a
  snapshot is asked for, when a sync finishes and when a reload fails. So it moves with traffic and retries, not on
  a timer.
- `haso_house_entities == 0` is the unsynced signal.
- `haso_key_days_until_expiry` is the days until the FIRST client loses access. For each client, take the days its
  longest-lived key has left; the gauge is the smallest of those. It is `+Inf` when no client has a key that can
  expire. A suspended client does not count.
- `haso_outbox_depth` counts the unexpired items waiting for every client together (at most 32 a client).
- `haso_error_events_total` adds one for every `error`-level log line, whoever wrote it, under the event's name.
  `ErrorEvent` is exactly the `error` rows of section 3. Every series exists at zero from start-up, so
  `increase(haso_error_events_total[5m]) > 0` also catches the FIRST occurrence of an event.
- `keys.load.failed` is written, and so counted, only once an hour while a failure lasts. Alert on it with a longer
  window: `increase(haso_error_events_total{event="keys.load.failed"}[65m]) > 0`.

**Not on `/metrics`, on purpose.** Confirmations and button presses are not counted. When they happen says when
people are at home, and `/metrics` answers anyone on the machine. Their log events (`challenge.*`,
`witness.evidence.*`) and the span `challenge.wait` say all of it, to whoever reads the log. So a call that ends in a
question, a "no" or a press is counted like the calls beside it:

- a question (`needs_confirmation`) is `ok` in `haso_tool_calls_total` and `approved` in `haso_policy_decisions_total`;
- `haso_policy_decisions_total` gives the `tier` of a refusal only, and `none` with every `approved`: `witness` beside
  one would be a press;
- `haso_tool_refusals_total` gives the `reason` `none` to every refusal that has to do with a confirmation: a "no", one
  that came late or not at all, one that did not fit, and the call that could not be asked about (no way to ask, no
  button, too many questions open). The other reasons are given as they are;
- a `challenge` record is written to the trail, and is in neither `haso_audit_records_total` nor
  `haso_audit_write_duration_seconds`. One that could not be written is a failure like any other.

What the page cannot hide is that a call took long: a retry waits up to ten seconds for the press, and
`haso_tool_call_duration_seconds` has it. And `haso_confirmation_state_rejections_total` counts states that were refused
unread, forged or too old: a fault or an attack, not an answer.

### Conditions no error event reports

`increase(haso_error_events_total[5m]) > 0` pages for everything that is logged at `error`. These four conditions are
not logged at `error`. Each means the house cannot be controlled, or the server is blind:

| Rule | Means |
|---|---|
| `haso_ha_link_up == 0` for 2m | Home Assistant is unreachable. Only the warning `ha.link.down` is logged, and the house cannot be controlled. |
| `haso_house_entities == 0` for 2m | The mirror is unsynced. Every tool answers `unavailable`. |
| `haso_key_days_until_expiry < 14` | Some client's longest-lived key is about to expire: the threshold of the warning `keys.expiring`, whose `key_owner` names the client. A key that never expires reads `+Inf` and never matches. |
| `increase(haso_telemetry_export_failures_total[15m]) > 0` | Telemetry export is failing (a warning only). The series does not exist before the first failure, so this rule fires from the second failed batch of an outage. |

Do not write `increase()` rules on other labelled counters. Only `haso_error_events_total` has its series created at
zero, so elsewhere the first occurrence is invisible. `ha.voice.blocked` (the facade NEVER block) and
`audit.write.failed` are error events, and are already covered by the rule above.

Every histogram uses the same buckets, in seconds, set by the telemetry package:
`0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10`.

## 6. Redaction rules

These rules say what may never leave the server through telemetry. The typed field table of section 3 is how rule 2
is ENFORCED rather than hoped for.

1. **Never emitted, at any level:** an API key or its hash, the Home Assistant token, an `Authorization` header, a
   sealed `request_state`, an outbox URI or its token, audio.
2. **Never emitted as a field, attribute or label:** an entity id, an area or entity name, what a person said
   (`transcript`, utterance text), what a third party wrote (announcement text, logbook and system-log messages,
   Home Assistant error messages), state attributes. Counts (`entity_count`, `matched`, `items`) are emitted
   instead. Entity ids live in the **audit log**, which exists for that purpose and is not telemetry.
3. **Personal content** is never logged, at any level. What was said is in the audit log (`docs/CONTRACTS.md`, the
   audit record).
4. **The structlog redaction processor** is a backstop, not a licence. It drops any key named `authorization`,
   `token`, `key`, `secret`, `password`, `request_state`, `transcript`, `text` or `say`. It replaces any string
   value longer than 256 characters with its length (`<300 characters>`, `<640 bytes>`). The same rule is applied
   to span attributes before they reach OpenTelemetry.
5. **Exception messages are not logged.** `error_type` carries the class name. The crash events carry `where`, the
   `module:function:line` of the innermost frame of our own code. A library's traceback is kept on its own `debug`
   records only.
