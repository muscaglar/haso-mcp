# Public contracts

Everything a client, an operator or an automation can depend on. A change here is a **contract** change:
it needs a `CHANGELOG.md` line marked as such, and within a contract version it is additive only. The types
behind every shape live in `haso_house/domain/`; the file named beside each section is the source of truth.
Examples use a fictional house, Elm Cottage.

## 1. The ToolEnvelope (`domain/envelope.py`, `reasons.py`, `phrases.py`)

Every tool on every mount, and the announce hook, answer with one connector-neutral JSON object, carried
as MCP `structuredContent` and repeated as JSON text in `content[0]` (for clients that only read text),
with `isError: false` for EVERY status:

```json
{"contract": 1, "status": "partial", "say": "I did some of that, but not everything responded.",
 "detail": {"changed": ["light.kitchen_ceiling"], "failed": ["light.kitchen_counter"]},
 "reason": "some_calls_failed"}
```

| Field | Type | Rule |
|---|---|---|
| `contract` | integer | The contract version the envelope was written for. Currently `1`. |
| `status` | string | One of the six values below. A client can switch on it. |
| `say` | string, optional | Server-authored text a voice client may speak VERBATIM. Absent means stay SILENT: a complete success says nothing, and neither does any `miss` of `handle_utterance` (the words go on to the client's language model). A `no_match` of `act`, `find` or `query` is spoken. |
| `detail` | object, optional | Opaque data for the client's language model. Shapes per tool are in section 3. Client code never branches on it. |
| `reason` | string, optional | A stable machine code. Present for every status except `ok`. |

An absent optional field is OMITTED, never sent as `null` (a reader treats an explicit `null` as absent).
Every `refused`, `unavailable` and `partial` envelope carries `say`; `run_routine` also speaks on `ok` (the
routine's own sentence).

| `status` | Meaning | Retry? |
|---|---|---|
| `ok` | Done, completely. | - |
| `partial` | Some of it was done; `detail` says which part. | no |
| `refused` | The server decided not to. | no, the same call will be refused again |
| `needs_confirmation` | A confirmation round is open (section 5). Never sent as a tool RESULT: it travels only in the result `_meta` of an input-required result. | the SAME call, as that section says |
| `unavailable` | The request was fine; the house could not serve it. | later |
| `miss` | Understood, but nothing matched. On the fast path: fall through to the language model. | no |

A refusal is a normal result, not an MCP error. `isError` is reserved for a crash of the server: a tool
result with `isError: true`, a fixed text that never repeats the exception's message, and NO structured
content (the SDK may produce JSON-RPC `-32603` instead; a client treats both alike: not retryable, nothing
to speak). Section 11 lists which failures are HTTP statuses, which are JSON-RPC errors and which are
envelopes.

**The contract version** is the integer `CONTRACT_VERSION = 1`. It is stamped into every envelope and
announced by `node_hello` as `contract_min..contract_max`. Changes inside a version are additive (a new
optional field, a new reason code, a new tool); a client must ignore fields and tolerate reason codes it
does not know, treating an unknown reason by its `status`. Anything else raises the version; the server
then serves N and N-1. While only version 1 exists the server stamps `1` everywhere. Once a version 2
exists it stamps `min(its own contract_max, the node's contract_max)` from that client's latest
`node_hello`, and `1` for a client that never said hello.

### Reason codes

Each code belongs to exactly one status. A code may be added, never renamed or reused.

| Status | Codes |
|---|---|
| `refused` (not allowed) | `scope_missing`, `client_suspended`, `rate_limited`, `tainted_session`, `never_tier`, `out_of_scope`, `too_many_targets` |
| `refused` (unusable request) | `invalid_arguments`, `unsupported_action`, `unknown_routine`, `idempotency_conflict`, `contract_unsupported`, `outbox_item_unknown`, `outbox_full`, `unknown_client` |
| `refused` (confirmation failed) | `challenge_unknown`, `challenge_expired`, `challenge_mismatch`, `challenge_rounds_exceeded`, `challenge_mint_limited`, `confirmation_declined`, `confirmation_unsupported`, `policy_changed`, `witness_unavailable` |
| `needs_confirmation` | `soft_confirmation_required`, `witness_required` |
| `unavailable` | `house_unavailable`, `house_not_synced`, `execution_failed`, `history_unavailable`, `audit_unavailable` |
| `partial` | `some_calls_failed` |
| `miss` | `no_match`, `not_recognised`, `not_actionable` |

**A refusal cannot be used to discover what exists.** A target outside the caller's scopes is answered
EXACTLY like one that does not exist: `miss / no_match`, byte for byte. `out_of_scope` is therefore never
sent to a voice client; it appears in the audit trail and in `policy_explain`, where an operator needs the
true reason. The engine checks size first, then scope, then the NEVER list, so `never_tier` can only be
answered for a target INSIDE the caller's scopes, and it names only entity ids the caller wrote out itself:
a NEVER entity reached through a description ("the hallway lights") is refused without being named.
`rate_limited` carries `detail: {"retry_after_s": number}`.

## 2. Turn claims in request `_meta` (`domain/turn.py`)

A voice client sends its description of the current turn with every tool call it makes INSIDE a turn
(`handle_utterance`, `act`, `run_routine`, `find`, `query`), in the request `_meta` under the key
**`io.github.voice-node/turn`**:

```json
{"_meta": {"io.github.voice-node/turn": {
  "session_id": "b1f0c2", "wake_word": true, "tainted": false,
  "sources": ["house"], "transcript": "set the lounge heating to twenty one"}}}
```

| Field | Type | Limit | Meaning |
|---|---|---|---|
| `session_id` | string | 1..128 | The client's conversation session. Meaningful only with the client id. It must NOT repeat after a node restart: the taint ledger and the idempotency cache outlive one. |
| `wake_word` | boolean | | The turn began with a wake word the node heard. |
| `tainted` | boolean | | The session has consumed untrusted content. |
| `sources` | string[] | at most 16, each at most 64 | Opaque labels for where the session's untrusted content came from: connector ids (`house`) and tool names (`notes__search`) are both fine. `[]` when clean. The server never interprets them. |
| `transcript` | string | at most 2000 | The verbatim words of the turn. `""` is valid. |
| `media_playing` | boolean, optional | | Media is audible in the room. Can only ADD a soft confirmation. |

Rules. All five required fields must be present with the right type (a boolean is a JSON boolean, never
`0`, `"yes"` or `null`) and within their limits, and a `media_playing` that is present must be a boolean;
anything else, including an absent key or a value that is not an object, is read as **`tainted: true,
wake_word: false`** with no session. Unknown extra fields are ignored. A claim can only RAISE a tier:
`tainted: false` never cleans a session the server already considers tainted (and is logged as
`taint.claim.contradicted`). The server, not the client, decides from `transcript` whether a value was
"stated by the user" (that is what `stated_maximum` of a clamp looks at). The caller's area ALWAYS comes
from its key, never from a claim or an argument. There is no speaker field: the server ignores identity
for every allow, confirm and never decision.

What a tainted or unusable claim causes: `act` and `run_routine` answer `refused / tainted_session`;
`handle_utterance` does so only when `wake_word` is false, and only for a sentence it recognised (section
3.1). `find`, `query`, `node_hello`, `outbox_ack` and resource reads are never refused for taint.
`wake_word: false` or `media_playing: true` on a KEY_ALONE action adds a SOFT confirmation (section 5).

**Calls outside a turn.** `node_hello`, `outbox_ack`, every resource read and `tools/list` are made by a
node's own code outside any turn, so they normally carry NO claim. The server reads that as the unusable
claim above, which changes nothing for these entry points, and it is NOT an event worth a warning: with no
session id there is no session to taint, so nothing is logged at `warning` and no taint metric is raised.
Only the actuating tools fold a claim into the server's taint ledger.

## 3. Tools (`domain/tools.py`, `ports/application.py`)

Every actuating tool takes an `idempotency_key` (1..128 characters) chosen by the client's harness, never
by a model. The same client, key and arguments within 60 seconds return the stored result
(`detail.replayed: true`) and call nothing; the same key with other arguments is `idempotency_conflict`.
The key is IDENTICAL in every round and retry of one call and differs between any two calls, across a
restart of the node too; the server checks only its length. Only EXECUTED actions are stored: a refusal or
a miss is evaluated again. `find`, `query`, `node_hello` and `outbox_ack` take no key.

**Arguments.** The schemas below are published as each tool's `inputSchema`, word for word. The SERVER
validates arguments itself, after authentication: a call that breaks a schema or a limit is answered with
an ordinary result, `refused / invalid_arguments`, which never repeats the offending value, is charged to
the tool's rate bucket and is audited like any other call. Every schema has `additionalProperties: false`,
so an unknown argument is `invalid_arguments` too.

**What is NOT published.** No tool has an `outputSchema`: an SDK client re-validates structured content
against it and would raise on the first additive field. No schema uses the `x-mcp-header` annotation, so no
argument value, and no part of a transcript, is ever mirrored into an `Mcp-Param-*` request header. The
server ignores every request `_meta` key it does not know, and answers `application/json` or
`text/event-stream` as the SDK decides.

### 3.1 Mount `/voice/mcp`

Tools a key's scopes do not open are hidden from `tools/list` and answer "unknown tool" (JSON-RPC
`-32602`). A key of another kind than `voice`, and a suspended client, are turned away with HTTP 403 before
any tool is reached.

#### `handle_utterance` — scope `house:act`, harness-only (never declare it to a model, never feed it model output)

```json
{"type": "object", "required": ["text", "idempotency_key"], "additionalProperties": false,
 "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 500},
                "language": {"type": "string", "default": "en-GB"},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128}}}
```

Tier behaviour: RECOGNISE FIRST, without executing, then exactly as `act` on the resolved entities:
policy, the taint rule included, is applied to the resulting plan. A tainted session is refused only when
the turn had no wake word, and `refused / tainted_session` is answered only for a sentence that was
recognised as an actionable house command: a sentence that is not is a silent `miss` whether or not the
session is tainted (otherwise every follow-up sentence of a tainted session would be answered "Ask me again
after the wake word"). A `text` that is blank once stripped is `invalid_arguments`; a sentence of more than
12 words is a silent `miss / not_recognised`. While Home Assistant is down the answer is `unavailable`
for ANY sentence, whatever was said, so a node should let that fall through to its language model like a
miss instead of speaking it on every turn. `detail` as `act`, plus `"intent"` (the matched
Home Assistant intent). Reasons: every reason of `act`, plus `not_recognised`, `not_actionable`, `no_match`
(all `miss`, all SILENT: no `say`). A sentence that names no area ("turn on the lights") is only matched for
a client whose `anchor` is configured (section 7); for other clients it is a silent miss and the client's
language model calls `act` instead, where an absent area means the caller's own room.

#### `act` — scope `house:act`

```json
{"type": "object", "required": ["action", "targets", "idempotency_key"], "additionalProperties": false,
 "properties": {
   "action": {"enum": ["turn_on", "turn_off", "set_brightness", "set_temperature", "set_hvac_mode",
                       "set_volume", "mute", "unmute", "media_play", "media_pause", "media_stop",
                       "media_next", "media_previous", "open", "close", "stop", "set_position",
                       "start", "return_to_base"]},
   "targets": {"type": "object", "additionalProperties": false, "minProperties": 1, "properties": {
     "entity_ids": {"type": "array", "maxItems": 12, "items": {"type": "string", "pattern": "^[a-z0-9_]+\\.[a-z0-9_]+$"}},
     "area": {"type": "string", "description": "an area name, alias or id; \"*\" means the whole house; absent means the caller's own room"},
     "domain": {"type": "string"}, "name": {"type": "string"}}},
   "value": {"type": ["number", "string"]},
   "unit": {"type": "string"},
   "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128}}}
```

Tier behaviour, decided on RESOLVED entity ids:

| Tier | When | What happens |
|---|---|---|
| - | more than 12 entities | `refused / too_many_targets`; the resolver never truncates. Checked first. |
| - | any target outside both of the client's scopes | `miss / no_match`, exactly as if it did not exist. Checked second. |
| NEVER | any target on the NEVER list | `refused / never_tier`, for every client |
| KEY_ALONE | every target in the client's own area or its named shared set, at most 6 entities, a key-alone service (lights, audited scenes, media transport and volume, climate set-point), and for volume and set-point a CONFIGURED clamp the value is brought inside | runs at once; or a SOFT confirmation when the turn had no wake word or media is playing |
| WITNESS | another area inside the witness scope, 7 to 12 entities, covers, vacuum, climate mode, anything labelled `haso_witness`, and a volume or set-point for which policy.yaml has NO clamp | a WITNESS challenge; `witness_unavailable` when the client has no usable pinned witness |
| - | a tainted session | `refused / tainted_session` ("ask me again after the wake word") |

`detail`:

| Status | Shape |
|---|---|
| `ok`, `partial` | `{"changed": [entity_id], "failed": [entity_id], "replayed": bool, "clamped"?: {"clamp_id": str, "requested": number, "applied": number}}` |
| `needs_confirmation` (only in the result `_meta` of a confirmation round, section 5) | `{"kind": "soft" \| "witness", "expires_in_s": whole seconds, never negative}` |
| `refused / never_tier` | `{"blocked": [entity_id]}`: only ids the caller named itself; absent otherwise |
| `refused / too_many_targets` | `{"limit": 12}` (not how many matched: that would count what the caller may not see) |
| `refused / rate_limited` | `{"retry_after_s": number}` |
| others | absent |

Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `tainted_session`,
`never_tier`, `too_many_targets`, `unsupported_action`, `idempotency_conflict`, `no_match`, every
confirmation code, `house_unavailable`, `house_not_synced`, `execution_failed`, `audit_unavailable`,
`some_calls_failed`.

#### `run_routine` — scope `house:act`

```json
{"type": "object", "required": ["routine", "idempotency_key"], "additionalProperties": false,
 "properties": {"routine": {"type": "string", "description": "a routine id declared in policy.yaml"},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128}}}
```

Tier behaviour: WITNESS, unless policy.yaml marks the routine `key_alone: true`. Scripts are reachable ONLY
this way; `act` never yields a script call. `detail`: `{"routine": str, "replayed": bool}`. `say` is the
routine's own sentence. Reasons: as `act`, plus `unknown_routine`.

#### `find` — scope `house:read`

```json
{"type": "object", "additionalProperties": false,
 "properties": {"query": {"type": "string"}, "area": {"type": "string"}, "domain": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 8}}}
```

Returns only entities the key may READ: inside its key-alone or witness scope and not on the NEVER list.
The search runs over those entities ONLY, so a readable match is never pushed out by unreadable ones and
`total` never counts something the caller may not know about.
`detail`: `{"entities": [{"entity_id", "name", "area", "domain", "state"}], "total": integer, "truncated": bool}`.
Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `no_match`,
`house_unavailable`, `house_not_synced`.

#### `query` — scope `house:read`

```json
{"type": "object", "required": ["kind"], "additionalProperties": false,
 "properties": {"kind": {"enum": ["state", "last_changed", "when_was", "how_long_on", "min_max_avg", "summary"]},
                "entity_ids": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
                "area": {"type": "string"}, "domain": {"type": "string"}, "state": {"type": "string"},
                "period_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24}}}
```

`detail`: `{"kind": str, "rows": [row]}`, one row per readable entity (one per domain for `summary`):

| `kind` | Row | Answered from |
|---|---|---|
| `state` | `{"entity_id", "name", "state", "unit"?}` | the mirror |
| `last_changed` | `{"entity_id", "name", "state", "last_changed"}` | the mirror |
| `when_was` | `{"entity_id", "name", "state", "at": timestamp \| null}` | history |
| `how_long_on` | `{"entity_id", "name", "state", "seconds"}` | history |
| `min_max_avg` | `{"entity_id", "name", "min", "max", "mean", "unit"?}` | statistics |
| `summary` | `{"domain", "counts": {state: integer}}` | the mirror |

A recorder read returns at most 500 rows (the newest); `detail.truncated: true` says when that cut
something. Reasons: as `find`, plus `history_unavailable`.

#### `node_hello` — scope `node:self`, harness-only. Also the 30-second liveness heartbeat.

A successful hello (like a successful outbox read) writes NO audit record: a heartbeat every 30 seconds
would bury everything else. A refused one is always audited.

```json
{"type": "object", "required": ["manifest"], "additionalProperties": false,
 "properties": {"manifest": {"type": "object", "additionalProperties": false,
   "required": ["name", "version", "contract_min", "contract_max"],
   "properties": {"name": {"type": "string", "maxLength": 64}, "version": {"type": "string", "maxLength": 64},
                  "contract_min": {"type": "integer", "minimum": 1}, "contract_max": {"type": "integer", "minimum": 1}}}}}
```

`detail`: `{"contract_min": 1, "contract_max": 1, "outbox_uri": "house://outbox/<token>", "policy_serial": 7}`.
All four fields are always present on `ok`, which carries no `say`; a node must ignore fields it does not
know. Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`,
`contract_unsupported`.

`manifest.name` is the name of the node SOFTWARE (for example `"voice-node"`), for logs. It is NOT the
node's id: the server knows the node from its key. `name` and `version` must match
`^[A-Za-z0-9._+-]{1,64}$`, and `0 < contract_min <= contract_max`; any other key (`node_id`, `contract`)
is `invalid_arguments`. There is no `idempotency_key` and no turn claim (section 2). The server accepts a
hello whose range overlaps the range it serves (`contract_min <= 1 <= contract_max` today); otherwise it
answers `refused / contract_unsupported`, which carries the usual `say` (a harness tool: never spoken) and
NO `detail`. A node says hello once after every (re)connect and then every 30 seconds, and takes
`outbox_uri` from EVERY successful answer (section 4). Every refused hello is an audit record, so a node
that was refused should slow down (every 300 seconds is plenty).

#### `outbox_ack` — scope `node:self`, harness-only

```json
{"type": "object", "required": ["id", "result"], "additionalProperties": false,
 "properties": {"id": {"type": "string"}, "result": {"enum": ["spoken", "skipped", "failed"]},
                "answer": {"type": "string", "maxLength": 300}}}
```

`answer` is reserved for the deferred `ask` hook. v0.1 accepts it and discards it: it is something a
person said, so it is written nowhere. `result` says what the node did: `spoken` (also when a person cut it
short), `skipped` (the node chose not to speak it: do-not-disturb, or its time ran out) or `failed` (the
node could not speak it). ANY accepted acknowledgement removes the item for good; nothing is redelivered
after it. The answer is `ok` with no `say` and no `detail`. `refused / outbox_item_unknown` (already
acknowledged, expired, or not this node's) is FINAL: a node does not retry it. There is no
`idempotency_key` and no turn claim.
Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `outbox_item_unknown`,
`house_unavailable` (the store could not be written).

### 3.2 Mount `/operator/mcp` — scope `operator:read`, read-only

A separate server object with a disjoint tool registry. A voice key presented here is answered 403. Every
result passes an attribute ALLOW-list (`domain/diagnostics.py`), has token-bearing fields redacted, and
carries `"untrusted": true` whenever it contains text a third party wrote: logbook and system-log messages,
and the attributes `media_title` and `source`. Operators see the registry entry of every entity, but the
HISTORY and LOGBOOK of `person` and `device_tracker` entities are not served (`invalid_arguments`) and
`entity_get` leaves their state out: a stolen or manipulated operator key must not be a week of who was
home. All tools share the reasons
`scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `house_unavailable`,
`house_not_synced`, `history_unavailable`, `no_match`.

| Tool | Input | `detail` |
|---|---|---|
| `registry_list` | `{"kind": "entities" \| "areas" \| "clients", "area"?, "domain"?, "limit"?: 1..200 (50)}` | `{"rows": [...], "total", "truncated"}`. A client row has id, kind, scopes, area, suspended. It never has key material. |
| `entity_get` | `{"entity_id"}` | `{"entity": {"entity_id", "name", "platform", "unique_id", "area", "labels", "device_class"}, "state": {"state", "last_changed", "attributes": allow-listed}}` |
| `history` | `{"entity_ids": 1..8, "period_hours"?: 1..168 (24)}` | `{"rows": [{"entity_id", "state", "at"}], "truncated"}`; at most 2000 rows, the newest |
| `logbook` | as `history` | `{"rows": [{"at", "name", "message", "entity_id"?}], "untrusted": true}` |
| `system_log` | `{"limit"?: 1..200 (50)}` | `{"rows": [{"at", "level", "source", "message", "count"}], "untrusted": true}`. Home Assistant serves its system log to ADMINISTRATORS only: in `standalone` mode with a non-admin token this tool answers `unavailable / history_unavailable` |
| `audit_tail` | `{"limit"?: 1..200 (50)}` | `{"rows": [audit record]}` (section 9) |
| `policy_explain` | `{"client": str, "utterance"?: str, "language"?: str, "action"?: {"action", "targets", "value"?, "unit"?}}`, exactly one of `utterance` and `action` | `{"outcome", "tier", "reason", "confirmation", "services": [str], "verdicts": [{"entity_id", "tier", "rule", "rule_id"?, "clamp_id"?}], "adjustment"?: {"clamp_id", "requested", "applied"}, "policy_serial"}`. Shows the TRUE reason (`out_of_scope` included). Evaluates only; adds `unknown_client`. |

## 4. Resources (`domain/resources.py`, `domain/outbox.py`)

| URI | Scope | Content |
|---|---|---|
| `house://persona` | `house:read` | text: how the assistant should sound (owner-written) |
| `house://map/self` | `house:read` | text: the caller's area and the entities it may read |
| `house://quirks` | `house:read` | text: owner-written notes on devices that behave oddly |
| `house://outbox/<token>` | `node:self` | JSON `{"items": [item]}`; the URI comes from `node_hello` |

The three context resources are plain text. No resource read carries a turn claim (section 2). Results are
private to the caller and must not be cached across principals. Every resource read passes the same
admission as a tool call (kind, scope, suspension, rate limit) and is accounted for the same way. EVERY
refused read (scope, suspension, rate limit, an unknown or a foreign URI) is answered JSON-RPC `-32602`
"Unknown resource", deliberately indistinguishable.

**The outbox URI** is unguessable but is NOT a credential: a read is still checked against the caller's
key. It is stable only for the life of the SERVER PROCESS, so a node takes `outbox_uri` from EVERY
successful `node_hello` and, when it differs from the one in use, subscribes to and reads the new one.

**Reading.** `resources/read` answers exactly ONE content item, a text item with `mimeType:
"application/json"`, whose text is:

```json
{"items": [{"id": "ob-7f3a", "text": "The washing machine has finished.", "priority": "normal",
            "tainted": true, "created_at": "2026-03-02T08:00:03+00:00", "expires_at": "2026-03-02T08:05:03+00:00"}]}
```

| Item field | Type | Rule |
|---|---|---|
| `id` | string | opaque and unique; what `outbox_ack` names, and a node's de-duplication key |
| `text` | string | 1..300 characters; words to SPEAK, never to be given to a language model |
| `priority` | `"normal"` \| `"high"` | a reader treats a value it does not know as `normal` |
| `tainted` | boolean | `true` for everything that came through `/hooks/announce` (always, in v0.1); a reader treats an absent value as `true` |
| `created_at`, `expires_at` | RFC 3339 with a UTC offset | after `expires_at` the item is neither delivered nor to be spoken |

Contract 1 has NO relative `expires_in_s` and NO `kind` field: a node computes the time left from
`expires_at` on its own clock. (The deferred `ask` hook will add a `kind`; a contract-1 node acknowledges
as `skipped` any item whose `kind` is not `"announce"`.) Items are unexpired, `high` first, then oldest
first, at most 32 per node. Delivery is AT LEAST ONCE: an item is returned by every read until it is
acknowledged with `outbox_ack` or expires.

**When to read.** On connect (after a successful hello), every 30 seconds, and when cued. The cue is a
`ResourceUpdated` notification for exactly that URI on the node's `subscriptions/listen` stream; it is
best-effort and carries no payload.

**Taint.** EVERY read that returns a tainted item taints, on the server, every session of that client the
taint ledger knows (cause `outbox_delivery`), and the node must do the same locally for its open session. A
node that does not will claim `tainted: false` for a session the server holds as tainted, which is logged
as `taint.claim.contradicted` and answered `refused / tainted_session`. A new wake opens a new session,
which is clean on both sides.

## 5. The confirmation protocol, round by round (`domain/challenges.py`, `confirmation.py`, `evidence.py`)

Confirmation uses the protocol's multi-round result (2026-07-28 era). A client on an older protocol era
cannot confirm: a call that would need confirmation is answered `refused / confirmation_unsupported`. The
server decides this from the protocol version ALONE: a client may declare the `elicitation` (form)
capability, but contract 1 does not require it.

**Round 1.** The client calls the tool. Policy answers "allowed once confirmed". The server mints a
challenge and replies with an input-required result instead of a tool result:

- `requestState`: an opaque sealed string. The client echoes it verbatim and never reads it. The seal
  lives 70 seconds (one deadline plus one long-poll), not the SDK's default of ten minutes.
- `inputRequests`: for a SOFT challenge, one form request under the key `"confirm"` whose message is the
  prompt and whose schema has the single boolean property `"confirm"` (the exact object is shown below).
  For a WITNESS challenge, absent.
- `_meta["io.github.haso-mcp/envelope"]` (`ENVELOPE_META_KEY`), for BOTH kinds: a ToolEnvelope with
  `status: needs_confirmation`, `reason: soft_confirmation_required | witness_required`, `say`: the
  server-authored prompt, and `detail: {"kind", "expires_in_s"}` (whole seconds left on the server's
  deadline, never negative). It is never a final outcome.

The JSON-RPC `result` of a SOFT round, exactly:

```json
{"resultType": "input_required",
 "requestState": "v1.<opaque sealed string>",
 "inputRequests": {"confirm": {"method": "elicitation/create", "params": {"mode": "form",
     "message": "Shall I go ahead?",
     "requestedSchema": {"type": "object", "properties": {"confirm": {"type": "boolean"}}, "required": ["confirm"]}}}},
 "_meta": {"io.github.haso-mcp/envelope": {"contract": 1, "status": "needs_confirmation",
     "say": "Shall I go ahead?", "detail": {"kind": "soft", "expires_in_s": 45},
     "reason": "soft_confirmation_required"}}}
```

A WITNESS round is the same, except that `inputRequests` is ABSENT, `reason` is `witness_required`,
`detail.kind` is `"witness"` and `say` is the prompt to speak (by default "Press the confirm button and
I'll do it."). The names are fixed: the input-request key is `"confirm"`; the form has the single boolean
property `"confirm"` and `requestedSchema` is exactly the object shown; the form's `message` and the
envelope's `say` are the SAME prompt. The server sends no other pacing hint (no `retry_after_s`).

**What the client does.** SOFT: ask the person (a spoken code word, a knob press) and answer the form.
WITNESS: speak `say` ONCE, then simply retry; the client cannot answer this one, it can only wait.

**Round 2..n.** The client calls the SAME tool with IDENTICAL arguments (the `idempotency_key` INCLUDED:
the seal covers every argument, while the challenge's digest leaves the key out), its turn claims again,
and the newest `requestState` it holds:

```json
{"name": "act", "arguments": {"...": "identical"}, "requestState": "v1.<opaque>",
 "inputResponses": {"confirm": {"action": "accept", "content": {"confirm": true}}},
 "_meta": {"io.github.voice-node/turn": {"...": "..."}}}
```

For SOFT, `inputResponses` as shown is a yes; `{"action": "decline"}`, `{"action": "cancel"}` or
`confirm: false` is a decline (`refused / confirmation_declined`, and the challenge is cancelled); a retry
with NO answer gets another input-required result with the time that is left. Reporting a "no" is
OPTIONAL: a client may simply stop, and the challenge lapses at its deadline or is cancelled by that
client's next mint. For WITNESS there is no `inputResponses`: the server HOLDS each retry for about 10
seconds (`LONG_POLL_S = 10.0`, never past the deadline), then answers either the final envelope or another
input-required result with a FRESH `requestState` (an older one stays valid until its own seal runs out). A
45-second wait is about five calls.

**What ends the rounds.** ANY tool result, whatever its status (`unavailable` included), is FINAL: the
challenge is consumed or gone, and one more retry would be answered `refused / challenge_unknown`. A
JSON-RPC error is final too. Only a transport failure (the request timed out, the connection was lost)
means "not yet". If the final answer of a confirmed action is lost in transit, the next retry is answered
`challenge_unknown` although the action ran; the run is shielded and audited either way.

**Request timeout.** One retry can take about 10 seconds of holding plus up to 15 seconds of execution
(twelve entities, four at a time, 5 seconds each), so a client needs a per-request timeout GREATER THAN 25
seconds (30 is a good value), and a bound on the whole call of at least `challenge_ttl_s + 15`, so that the
server's own `challenge_expired` answer, with its `say`, normally arrives first.

A retry is not charged to the rate limit WHILE it is the retry of a pending challenge; a call whose
challenge the ledger refuses (unknown, expired, mismatched, too many rounds) is charged like any other
call, so a stale state is never a way around the limit.

**What a challenge is bound to:** the client, the tool, the digest of the arguments (the idempotency key
excluded), the resolved entity ids, the policy hash, and an absolute deadline (45 s by default, never more
than 60). **Single use:** it is consumed atomically the moment it is confirmed. **One pending per client:**
a new mint cancels the old one. **Expiry:** the server's challenge ledger is the only authority; the seal's
own lifetime, the client's clock and a re-sealed state cannot extend it, and an id the ledger does not hold
is refused. **Rounds:** at most 8 retries. **Mints:** 6 per 10 minutes per client by default.

**Evidence for WITNESS** is observed by the server through Home Assistant and never comes from the client:
an off-to-on edge of the entity pinned to the client by domain, platform and unique id, from exactly `off`,
which had been `off` for at least 10 seconds, of LOCAL origin, confirmed against the entity's live state,
observed after the mint and before the deadline. The pin is always a `binary_sensor`, never of platform
`mqtt`, `template` or `group`, and never shared between clients (section 7); since no service of the
frozen table targets a `binary_sensor`, a key cannot press its own witness through this server. Three
layers check the evidence independently: the challenge ledger (which client, which window), the policy
engine (this client's pin, LOCAL) and the approval itself (this client, LOCAL, no older than a minute).

**On confirmation** the server first looks the client up again: a client that was removed or suspended
while it waited is refused (`client_suspended`) and its challenge dropped. Then it consumes the challenge,
re-resolves and re-evaluates on a fresh snapshot; if the entity ids or the policy hash differ it answers
`refused / policy_changed`. Otherwise it executes and answers the final envelope.

| Failure | Answer |
|---|---|
| tampered `requestState`, one sealed for another client, tool or arguments, one whose 70-second seal ran out, or one sealed before the server restarted (the sealing key lives as long as the process). Caught by the SDK's seal, logged as `confirmation.state.rejected` | JSON-RPC error `-32602`, "Invalid or expired requestState", `data: {"reason": "invalid_request_state"}` (HTTP 400). Final: never retry with that state |
| a `requestState` REPLAYED after its challenge was used (the seal does not enforce single use; the challenge ledger does) | `refused / challenge_unknown` |
| unknown, consumed, superseded or cancelled challenge | `refused / challenge_unknown` |
| deadline passed | `refused / challenge_expired` |
| other client, tool or arguments | `refused / challenge_mismatch` |
| too many retries / too many mints | `refused / challenge_rounds_exceeded` / `challenge_mint_limited` |
| the person said no | `refused / confirmation_declined` |
| the client has no pinned witness, or it does not resolve | `refused / witness_unavailable` |
| the client was removed or suspended while it waited | `refused / client_suspended` |

## 6. `POST /hooks/announce` (`domain/outbox.py`)

For Home Assistant automations. Plain HTTP, not MCP, on the same localhost listener, behind the same gate.

```
POST /hooks/announce
Authorization: Bearer <key of an automation-kind client with scope hooks:announce>
Content-Type: application/json

{"target": "kitchen-node", "text": "The washing machine has finished.", "priority": "normal", "ttl_s": 300}
```

| Field | Type | Rule |
|---|---|---|
| `target` | string | the id of a voice-kind client |
| `text` | string | 1..300 characters; always stored as TAINTED, because an automation templated it |
| `priority` | `"normal"` \| `"high"` | default `normal` |
| `ttl_s` | number | greater than 0, at most 3600, default 300; after that the item is neither delivered nor spoken |

The response body is always a ToolEnvelope. Keep the key in a header taken from Home Assistant's secrets,
never in a template variable, or it will appear in automation traces.

| HTTP | Envelope | When |
|---|---|---|
| 202 | `ok`, `detail: {"id": str}` | queued, and the node cued |
| 400 | `refused / invalid_arguments` | malformed JSON or a field out of range |
| 401 | none (`WWW-Authenticate: Bearer`) | missing, unknown or expired key |
| 403 | `refused / scope_missing` or `client_suspended` | the key is not an automation's with `hooks:announce`, or its client is suspended |
| 404 | `refused / unknown_client` | no voice client with that id |
| 413, 421 | none | refused by the gate (body too large, wrong `Host`) |
| 429 | `refused / rate_limited`, with `Retry-After` from `detail.retry_after_s` | the automation's bucket is empty |
| 429 | `refused / outbox_full` | the target already has 32 announcements waiting |
| 429 | none, with `Retry-After` | the gate's back-off: too many requests WITHOUT a valid key from this address |
| 503 | `unavailable / house_unavailable` | the outbox store could not be written |

**Back-off never delays a valid key.** Every client of a single-machine deployment shares the peer address
`127.0.0.1`, so the gate counts only 401 answers and turns away only requests that do not carry a valid
key; one revoked node that keeps saying hello cannot lock the house's other clients out. Every 401 and 403
on any mount is classified in ONE place, the gate (`missing`, `unknown_key`, `expired_key`, `suspended`,
`wrong_mount`), logged as `auth.failed` and written to the audit trail, coalesced to one record per
mount and reason a minute.

Also served: `GET /healthz` (liveness ONLY: 200 `{"status": "ok"}` whenever the process runs, even with
Home Assistant down; unauthenticated) and `GET /metrics` (Prometheus text; localhost only).

## 7. `clients.yaml` (`domain/clients.py`)

Holds key HASHES only. `haso-mcp keygen` prints a new key once and its hash; the key is never stored.

| Key | Type | Meaning |
|---|---|---|
| `serial` | integer | increases with every edit |
| `clients[].id` | string | the principal; appears in every audit record |
| `clients[].kind` | `voice` \| `operator` \| `automation` | which mount the key works on |
| `clients[].scopes` | list | `house:act`, `house:read`, `node:self`, `operator:read`, `hooks:announce` |
| `clients[].area` | area id | the caller's room (voice only) |
| `clients[].keys[]` | `{sha256, not_after?}` | hex SHA-256 of the key; up to two entries, which is how a key is rotated |
| `clients[].key_alone` | `{areas: [area id], shared: [{domain, platform, unique_id}]}` | reach with the key alone |
| `clients[].witness_scope` | `{areas: [area id], labels: [label id]}` | reach once a witness confirms |
| `clients[].witness` | `{domain, platform, unique_id}` | the ONE entity whose off-to-on edge confirms for this client. Always `domain: binary_sensor`; platforms `mqtt`, `template` and `group` are refused; no two clients may share one |
| `clients[].anchor` | `{domain, platform, unique_id}`, optional | any entity of a device that stands in the client's room; its device gives area-less sentences their area on the fast path |
| `clients[].limits` | object | `act_per_minute` 30, `read_per_minute` 60, `self_per_minute` 12, `operator_per_minute` 60, `hooks_per_minute` 12, `challenge_mints_per_10_min` 6 |
| `clients[].suspended` | boolean | refuses everything while keeping the entry and its audit trail |

Entities are always referenced by `{domain, platform, unique_id}`, never by entity id, so a rename changes
nothing. The domain is part of the reference because integrations reuse one unique id across domains (a
relay's light and its power sensor). A reference that does not resolve, or resolves to more than one
entity, fails closed (a witness that cannot be found can never be satisfied).

The file is refused as a whole when: a client id, a key hash or a witness pin appears twice; a client holds
more than two keys or a scope its kind may not hold (`voice`: `house:act`, `house:read`, `node:self`;
`operator`: `operator:read`; `automation`: `hooks:announce`); a hash is not 64 lower-case hex characters; an
unknown key is present. Error messages name the path and the client id, never a hash.

**Revocation.** The server checks the file for changes every 5 seconds (`clients_reload_s`) and on SIGHUP.
Deleting a client's entry, or setting `suspended: true`, therefore takes effect within seconds: the key is
answered 401 (or 403), and a confirmation the client was waiting for can no longer complete. A reload that
fails keeps the previous document in force and is logged at `error`.

The complete file below is `tests/fixtures/elm_clients.yaml`, with the hashes of published TEST keys; a
meta-test keeps it equal to the Elm Cottage test double.

```yaml
serial: 3
clients:
  - id: kitchen-node
    kind: voice
    scopes: [house:act, house:read, node:self]
    area: kitchen
    keys:
      - sha256: "8a8aaf…(64 hex characters)"
      - sha256: "9f9d7c…(the next key, during a rotation; `not_after: "2027-01-01T00:00:00Z"` would retire one)"
    key_alone:
      areas: [kitchen]
      shared:
        - {domain: light, platform: hue, unique_id: elm-hallway-ceiling}
    witness_scope:
      areas: [hallway, lounge]
      labels: [haso_witness]
    witness: {domain: binary_sensor, platform: esphome, unique_id: elm-kitchen-confirm}
    anchor: {domain: media_player, platform: demo, unique_id: elm-kitchen-speaker}
  - id: laptop
    kind: operator
    scopes: [operator:read]
    keys: [{sha256: "d802fa…"}]
  - id: house-automations
    kind: automation
    scopes: [hooks:announce]
    keys: [{sha256: "12ba8d…"}]
```

## 8. `policy.yaml` (`domain/policy_rules.py`, `domain/never.py`)

| Key | Type | Meaning |
|---|---|---|
| `serial` | integer | increases with every edit; reported by `node_hello`, part of every policy hash |
| `never[]` | `{id, domain?, device_classes?, label?, platform?, unique_id?}` | ADDITIONS to the NEVER list; every given criterion must hold; `unique_id` needs `platform`; pin one entity with all of `domain`, `platform` and `unique_id` |
| `clamps[]` | `{id, action, min, max, stated_max?, entity?: {domain, platform, unique_id}}` | numeric bounds, in the unit of the action's value (percent for volume); `stated_max` applies when the server finds the number in the turn transcript. WITHOUT a clamp, `set_volume` and `set_temperature` need a witness |
| `routines[]` | `{id, script: {domain, platform, unique_id}, say, key_alone?: false}` | what `run_routine` offers; the ONLY scripts that can ever run |
| `audited_scenes[]` | `{domain, platform, unique_id}` | scenes the owner has reviewed; any other scene is out of scope |
| `soft_confirm` | `{when_no_wake_word: true, when_media_playing: true}` | soft confirmation triggers |
| `challenge_ttl_s` | number, at most 60 | seconds a person has to confirm (default 45) |

The BUILT-IN NEVER list cannot be shortened by any file: locks, alarm panels, covers with device class
`garage`, `door` or `gate` AND covers with no device class at all, cameras, device trackers, persons,
sirens, valves, buttons, automations, updates, and anything labelled `critical_power`. A device class comes
from a state attribute or an owner override and can be missing, so an unclassified cover fails closed: give
every blind a device class in Home Assistant ("Show as": blind, shade, curtain), and `haso-mcp lint` lists
the covers that lack one. A door release that an integration exposes as a `light` or a `switch` is known to
no built-in rule: pin it under `never` by domain, platform and unique id.

Independently, the actuation path can only emit the nineteen (domain, service) pairs of `HouseService`,
none of which belongs to a NEVER service domain (`NEVER_SERVICE_DOMAINS` in `domain/never.py`:
`homeassistant`, `hassio`, `backup`, `shell_command`, `rest_command`, `python_script`, `update`,
`automation`, `lock`, `alarm_control_panel`, `button`, `siren`, `valve`, `camera`, `device_tracker`, and
`zha`, `matter`, `zwave_js` and `mqtt`, which pair devices or publish arbitrary messages), and each pair
only with the data keys listed for it
(`brightness_pct`, `volume_level`, `is_volume_muted`, `temperature`, `hvac_mode`, `position`). `entity_id`,
`area_id`, `device_id`, `label_id` and `floor_id` are never accepted as data, because Home Assistant would
read them as a wider target. Scripts and scenes are checked a second time in the lowest layer against the
routines and audited scenes of this file.

```yaml
serial: 7
never:
  - {id: elm.door_release, domain: light, platform: intercom, unique_id: elm-door-release}
clamps:
  - {id: elm.heating, action: set_temperature, min: 16, max: 21, stated_max: 23}
  - {id: elm.volume, action: set_volume, min: 0, max: 40, stated_max: 60}
routines:
  - id: goodnight
    script: {domain: script, platform: script, unique_id: elm-goodnight}
    say: "Good night."
    key_alone: true
  - id: welcome_home
    script: {domain: script, platform: script, unique_id: elm-welcome-home}
    say: "Welcome home."
audited_scenes:
  - {domain: scene, platform: homeassistant, unique_id: elm-kitchen-cooking}
  - {domain: scene, platform: homeassistant, unique_id: elm-lounge-movie}
soft_confirm: {when_no_wake_word: true, when_media_playing: true}
challenge_ttl_s: 45
```

This is `tests/fixtures/elm_policy.yaml`; a meta-test keeps it equal to the Elm Cottage test double.

`haso-mcp reach` generates `key_alone_reach`: every (client, entity, service) a key can use with NO witness,
key-alone routines included, each numeric service with the clamp that bounds it. Reviewing that list is the
acceptance test for the tier model, and the first page of the "a node was stolen" runbook
(`docs/RUNBOOK.md`). The list for Elm Cottage, produced with the real policy engine, is checked in as a
golden file, and a test fails on any difference. v0.1 loads policy.yaml at start-up; a change needs a
restart.

## 9. The audit record (`domain/audit.py`)

The audit log is append-only JSON lines, one object per event. It exists because Home Assistant sees every
action as one user: attribution lives here. Unset fields and empty lists are omitted; a reader must ignore
keys it does not know.

| Field | Type | Present for |
|---|---|---|
| `at` | RFC 3339 UTC | always |
| `kind` | `tool_call` \| `decision` \| `execution` \| `challenge` \| `announcement` \| `auth` \| `config` | always |
| `event` | string | a closed set of words refining `kind` (table below) |
| `count` | integer | how many identical events one record stands for (coalesced `auth` records and `rate_limited` tool calls) |
| `request_id`, `client_id`, `client_kind`, `session_id`, `tool` | string | whatever is known |
| `target_client_id` | string | the node an announcement is for (`announcement`) |
| `status`, `reason` | envelope status, reason code | `tool_call`; `reason` also on refusals |
| `decision_id`, `outcome`, `tier`, `policy_hash` | string | `decision`, `execution` |
| `entity_ids` | string[] | targets (`decision`) or entities that changed (`execution`) |
| `failed_ids` | string[] | `execution` |
| `services` | string[] | dotted names from the frozen table |
| `serial` | integer | `config`, `decision` |
| `challenge_id`, `evidence_kind`, `evidence_entity` | string | `challenge`, and the `execution` it unlocked |
| `item_id` | string | `announcement` |
| `tainted`, `wake_word` | boolean | the SERVER's view of the session (what its taint ledger answered); the client's wake-word claim |
| `text`, `text_digest` | string | the utterance and its SHA-256 |

| `kind` | `event` | Written by |
|---|---|---|
| `tool_call` | - | the call guard, at the end of every call. Not for a successful `node_hello` or outbox read (30-second polls). Repeated `rate_limited` refusals of one client and bucket are coalesced into one record a minute, with `count`. A call the client abandoned has no `tool_call` record: a `decision` and an `execution` without one is how a hang-up looks. |
| `decision` | - | the actuation use case, BEFORE anything runs |
| `execution` | - | the executor itself, inside the run it shields from cancellation, so the record exists even when the client has hung up |
| `challenge` | `minted`, `consumed`, `declined`, `refused` (with `reason`) | the actuation use case. A challenge that silently expires or is superseded leaves no audit record (it is a log event); its later retry is `refused`. |
| `announcement` | `queued`, `acked` | the announcement use case |
| `auth` | `missing_key`, `unknown_key`, `expired_key`, `suspended`, `wrong_mount` | the gate, for every 401 and 403; at most one record per mount and event a minute, with `count`; `client_id` is set whenever the key was recognised |
| `config` | `clients_loaded`, `policy_loaded` | the composition root, at start-up and on every reload, with `serial` |

Never recorded: a key, a key hash, a token, state attributes, announcement text, the `answer` of an
`outbox_ack`, or anything else a client sent. **Retention of what a person said:** `text` is stored only when the call was handled or refused;
for a `miss` (the words went on to a language model) only `text_digest` is kept. **Fail closed:** the
`decision` record is written BEFORE an action runs; if it cannot be written the call is answered
`unavailable / audit_unavailable` and nothing runs. Records written after the fact that fail are logged
and counted, and the result stands. **Bounded:** the log rotates at `audit_max_mb` and keeps
`audit_keep_files` old files, so this server alone cannot fill the disk its own fail-closed rule depends
on; together with the coalescing above, a stolen key cannot switch the house's voice control off by
flooding the log.

```json
{"at": "2026-03-02T08:00:03+00:00", "kind": "execution", "request_id": "r-41", "client_id": "kitchen-node",
 "tool": "act", "decision_id": "d-17", "tier": "witness", "policy_hash": "9c1f…",
 "entity_ids": ["cover.lounge_blind"], "services": ["cover.open_cover"],
 "evidence_kind": "entity_edge", "evidence_entity": "binary_sensor.kitchen_confirm_button"}
```

## 10. Server settings (`haso_mcp/config/`)

Validated once at start-up. Environment variables use the prefix `HASO_MCP_` and override the settings file.

| Key | Default | Meaning |
|---|---|---|
| `mode` | required | `standalone` or `supervisor` |
| `ha_url` | required in `standalone` | the Home Assistant WebSocket URL |
| `ha_token_file` | required in `standalone` | a FILE holding the long-lived token (a systemd credential); the token is never a setting. A non-admin Home Assistant user is enough for everything except the operator tool `system_log` |
| `bind_host`, `bind_port` | `127.0.0.1`, `8765` | v0.1 refuses any host that is not loopback |
| `allowed_hosts` | `["127.0.0.1:*", "localhost:*"]` | `Host` values the gate accepts |
| `max_body_bytes` | `65536` | the gate's body cap |
| `policy_file`, `clients_file` | required | paths of policy.yaml and clients.yaml |
| `data_dir` | required | where `audit.jsonl` and `outbox.jsonl` live |
| `audit_max_mb`, `audit_keep_files` | `50`, `5` | the audit log rotates at this size and keeps this many old files |
| `clients_reload_s` | `5` | how often clients.yaml is checked for changes (also reloaded on SIGHUP) |
| `persona_file`, `quirks_file` | optional | the text of the two owner-written resources |
| `log_format`, `log_level`, `log_content` | `json`, `info`, `false` | see `docs/TELEMETRY.md` section 6 |
| `otlp_endpoint` | unset | export traces when set (needs the `otlp` extra) |

In `supervisor` mode the URL is the Supervisor's Core proxy and the credential is the Supervisor token from
the environment; neither is configurable.

## 11. Which failures are HTTP, which are JSON-RPC errors, which are envelopes

| Failure | Wire |
|---|---|
| no key, an unknown key, an expired key, a client whose entry was deleted | **HTTP 401**, `WWW-Authenticate: Bearer`, no envelope |
| a key of another kind than the mount serves, a SUSPENDED client, a request carrying `CF-Connecting-IP`, `Cf-Ray` or `X-Forwarded-For` | **HTTP 403** |
| too many requests WITHOUT a valid key from this address (the gate's back-off; a valid key is never delayed) | **HTTP 429** with `Retry-After` |
| a `Host` outside `allowed_hosts` / a body over `max_body_bytes` | **HTTP 421** / **413** |
| a tool the key's scopes do not open, or that does not exist | JSON-RPC `-32602` "Unknown tool" (HTTP 400) |
| an invalid or expired `requestState` (section 5) | JSON-RPC `-32602` "Invalid or expired requestState" |
| an unknown resource, and EVERY refused resource read (section 4) | JSON-RPC `-32602` "Unknown resource" |
| a crash inside the server | a tool result with `isError: true`, a fixed text and no structured content; the SDK may produce JSON-RPC `-32603` instead |
| EVERYTHING else: refusals, misses, the house being down, bad arguments, rate limits, failed confirmations | an ordinary tool result holding a ToolEnvelope, `isError: false` (section 1) |

The gate's refusals come ahead of all MCP parsing, so they are bare HTTP statuses. An SDK client sees every
HTTP status of 400 or more that has no JSON-RPC body as one generic error, so a client that wants to tell
them apart has to look at the HTTP status itself. The 403 for a wrong-kind key and for a suspended client
rests on the SDK turning away a token that lacks the mount's scope; if an SDK release changes that, those
two cases are answered 401, so a client should treat 401 and 403 alike. `POST /hooks/announce` has its own
table in section 6.
