# Public contracts

This document lists everything a client, an operator or an automation can depend on. Read it when you write
a client, configure a house, or read the audit trail.

- A change here is a **contract** change. It needs a `CHANGELOG.md` line marked as such.
- Within a contract version, a change is additive only.
- The types behind every shape live in `src/haso_house/domain/`.
- Each section heading names the file that is the source of truth. Its path is written from `src/haso_house/`
  unless it begins with `haso_mcp/`.
- Examples use a fictional house, Elm Cottage.

| Section | Answers |
|---|---|
| 1. The ToolEnvelope | what every answer looks like; the statuses and the reason codes |
| 2. Turn claims | what a voice client says about the turn, and why it can only raise |
| 3. Tools | idempotency, a call sent again, dry run, arguments, spoken forms |
| 3.1 Mount `/voice/mcp` | `handle_utterance`, `act`, `run_routine`, `undo`, `run_scene`, `save_scene`, `find`, `query`, `weather`, `location`, `node_hello`, `outbox_ack`: each under a heading of its own, schema first |
| 3.2 Mount `/operator/mcp` | `registry_list`, `entity_get`, `history`, `logbook`, `system_log`, `audit_tail`, `policy_explain`, and the values of its `rule` |
| 3.3 Mount `/household/mcp` | `agenda`, `notes_search`, `notes_read`, `notes_append`, `todo_list`, `todo_add`, `todo_done`, `send_to_phone`, `say_in_room` |
| 4. Resources | the context documents, the vocabulary among them, and the outbox |
| 5. The confirmation protocol | both rounds, what a challenge is bound to, what a press must be |
| 6. Announcements | how the house speaks: a text helper, pulled |
| 7. `clients.yaml` | keys, scopes, reach, the witness pin, RATE limits (`clients[].limits`) |
| 8. `policy.yaml` | NEVER, clamps, routines, audited scenes, the weather entity, the location, the ENTITY caps (`limits`), colours, agent scenes, spoken forms |
| 9. The audit record | where the trail is, every field, what is never recorded |
| 10. Server settings | every `HASO_MCP_*` variable and its default |
| 11. Which failures are HTTP | 401, 403, 429 and the rest, against JSON-RPC errors and envelopes |
| 12. `household.yaml` | calendars, notes, mail ingest, to-do lists, phones, the speech script and its rooms |
| 13. Agent scenes | the file the server keeps them in, and `haso-mcp scenes list` and `delete` |
| 14. `haso-mcp init` | what it drafts from a house, what it promises, and its JSON report |

## 1. The ToolEnvelope (`domain/envelope.py`)

Every answer of every tool has the same shape, the ToolEnvelope. Read this section first if you write a
client.

Every tool on every mount answers with one connector-neutral JSON object:

- It is carried as MCP `structuredContent`.
- It is repeated as JSON text in `content[0]`, for clients that only read text.
- It comes with `isError: false` for EVERY status.

```json
{"contract": 1, "status": "partial", "say": "I did some of that, but not everything responded.",
 "detail": {"changed": ["light.kitchen_ceiling"], "failed": ["light.kitchen_counter"]},
 "reason": "some_calls_failed"}
```

| Field | Type | Rule |
|---|---|---|
| `contract` | integer | The contract version the envelope was written for. Currently `1`. |
| `status` | string | One of the six values below. A client can switch on it. |
| `say` | string, optional | Server-authored text a voice client may speak VERBATIM. Absent means stay SILENT. Speak it whenever it is there, whatever the `status`. A complete success of `act` says nothing. Neither does any `miss` of `handle_utterance` (the words go on to the client's language model). A `no_match` of `act` or `query` is spoken. `find` has none: nothing found is `ok` with no entities, and silent. |
| `detail` | object, optional | Opaque data for the client's language model. Shapes per tool are in section 3. Client code never branches on it. |
| `reason` | string, optional | A stable machine code. Present for every status except `ok`. |

An absent optional field OF THE ENVELOPE is OMITTED, never sent as `null`. A reader treats an explicit `null`
as absent. A row inside `detail` may hold a `null` where its shape below says so. An explicit `null` in the
ARGUMENTS of a call is `invalid_arguments`.

**When there is a `say`.** Every `refused`, `unavailable` and `partial` envelope carries `say`. A few `ok`
answers speak too:

- `run_routine`: the routine's own sentence, or, after a run with a length of time, the one of its `length`
  (section 8).
- A `handle_utterance` whose sentence named a routine (section 3.1).
- An `act` or `handle_utterance` after which a light could not take all of a `set_light`: "Done, but 1 of
  those lights can't take the colour." (section 3.1).
- An `act` whose `unmute` sent nothing to a player that cannot mute, because the server remembers no volume
  of it: "Done, but I don't know what volume one of them was at. Tell me a volume." (section 3.1).
- `save_scene` ("Saved.").
- A run of an agent scene some of whose lights the house no longer has: "Done, but 1 of those lights isn't
  there any more." (section 3.1).
- `send_to_phone`: "Sent to Alice's phone." (section 3.3).
- `say_in_room`: "Said it in the Kitchen." (section 3.3).
- `undo`: "Undone." `notes_append`: "Noted." `todo_add`: "Added.", or "Added 3 things." `todo_done`: "Ticked
  off.", or "Ticked off 3 things."

**The words are fixed.** Each reason has a fixed sentence (`DEFAULT_SAY` in
`src/haso_house/domain/envelope.py`). Some reasons are worded by their CAUSE instead, in the fixed templates
below; `no_match`, `some_calls_failed` and `history_unavailable` have words of their own at some tools
(sections 3.1 and 3.3). A template holds whole numbers, and never an entity, a name or an area, with these
exceptions. The prompt for a press names the one area it acts in, or the routine (section 5). The question
every `save_scene` asks names the area and the scene, because that is what the person says yes to. The answer
of a `send_to_phone` that was sent names the person, as household.yaml spells the name, because that is whom
the person asked for. The answers of a `say_in_room` name rooms, as household.yaml spells them: the room it
was said in, or, for a room household.yaml does not list, every room it does, because those are where the
house can speak. The question of a client whose clients.yaml entry sets `confirm` names the action, the thing
and the room, because that is what the person says yes to; it names only what that client may read (section
5). The answer of a `todo_add` or `todo_done` that was done in part names the items that were not, in the
caller's own words, because a person who hears only a number cannot say them again (section 3.3). A routine's
own question is no template at all: it is the owner's line in policy.yaml (`ask`, section 8), said as written.

| Reason | When | `say` |
|---|---|---|
| `soft_confirmation_required` | no wake word, or the client says that media is playing (section 2) | "Shall I go ahead?" |
| `soft_confirmation_required` | a key-alone routine with its own question (`ask`, section 8), on EVERY run, after a wake word and with nothing playing too. Also when there was no wake word or media is playing as well: it is ONE question, the routine's own | its `ask`, as written: "Restart Home Assistant? The house will be offline for a minute or two." |
| `soft_confirmation_required` | ONLY the count asks for a witness, the client has none set up, and policy.yaml says `many_without_witness: ask` (the default; section 8). Also when the wake word is missing as well: it is ONE question | "That's 11 things at once. Shall I go ahead?" |
| `soft_confirmation_required` | anything else that asks a client whose entry sets `confirm` (section 7) | "Shall I turn off the lights in the Lounge?", "Shall I run goodnight?"; when the count asks, "That's 11 things at once. Shall I turn off the lights in the Lounge?" (section 5) |
| `soft_confirmation_required` | `save_scene`, every time (section 3.1) | "Shall I save the Lounge as date night?"; for a name an agent scene already has, "Shall I replace date night with the Lounge as it is now?" |
| `too_many_targets` | `save_scene`, for an area with more lights than one scene may keep: the key-alone cap the client meets | "That's more lights than one scene may keep, which is 6." |
| `witness_unavailable` | a witness IS set up for the client and cannot be seen now (its entity does not resolve) | "That needs the confirm button, which I can't see now." |
| `witness_unavailable` | no witness is set up, and ONLY the count asks for one: with `many_without_witness: refuse`, or for more than a yes can open | "That's 11 things at once. From here I can do up to 6 at a time." The second number is what would do from here: the key-alone cap this client meets, or, where more is asked about, what a yes opens |
| `witness_unavailable` | no witness is set up, and anything ELSE asks for one: the label `haso_witness`, a witness-tier service or routine, the witness scope, a number no clamp bounds | "That one always needs a confirm button, and none is set up for this speaker." |
| `invalid_arguments` | `send_to_phone`, for a note whose link or push would be too long to send (section 3.3) | "That's too long to send to a phone." |
| `invalid_arguments` | `send_to_phone`, for a note that holds a web address (section 3.3) | "I can't put a web address on a phone." |
| `invalid_arguments` | `say_in_room`, for a line that holds one of household.yaml's `speech.never_say` (section 3.3) | "I can't say that aloud. It could wake a speaker." It never repeats the word |
| `invalid_arguments` | `say_in_room`, for a room household.yaml's `speech` does not list (section 3.3) | "I can only speak in the Kitchen or the Snug.", naming every room it lists, as it spells them |
| `soft_confirmation_required` | any of the rows above about ONE routine, for a run with a length of time (`for_minutes`, section 3.1) | the length is said too: "That's for six hours. Shall I go ahead?"; "Shall I run fountain off for six hours?"; after the routine's own `ask`, "It would be for six hours." |
| `length_not_allowed` | the length lies outside the routine's limits (`length`, section 8) | "I can do that for between fifteen minutes and a day."; where only one length is allowed, "I can do that for an hour only." |
| `length_not_allowed` | the routine takes no length | "I can't do that for a length of time." |
| `challenge_unknown` | the confirmation is used up, and by THIS call (same client, key and arguments; for a `save_scene` and a household write, the same question): it was carried out, that ended less than 60 seconds ago, and the answer was lost | what the lost answer said ("Saved.", for a scene; "Added.", for a list); "I've already done that." when it was silent |
| `challenge_unknown` | the same, from the moment the yes is used up until its run has ended | "I'm still working on that." |

Within one reason, only the words differ from row to row. The reason CODE, the tier and the audit record are
the same in every row.

| `status` | Meaning | Retry? |
|---|---|---|
| `ok` | Done, completely. | - |
| `partial` | Some of it was done; `detail` says which part. Also a SENTENCE that ran out of time, and may have been done (section 3.1), and a household write whose answer never came (section 3.3). | no |
| `refused` | The server decided not to. | not by a program: the same call is refused again. Exceptions: `rate_limited` after `detail.retry_after_s`, and `challenge_mint_limited` later. A confirmation that failed, or `policy_changed`, only when the person asks again. `tainted_session` of `handle_utterance` after the wake word |
| `needs_confirmation` | A confirmation round is open (section 5). Never sent as a tool RESULT: it travels only in the result `_meta` of an input-required result. | the SAME call, as that section says |
| `unavailable` | The request was fine; the house could not serve it. | later |
| `miss` | Understood, but nothing matched. On the fast path: fall through to the language model. | no |

**A refusal is a normal result, not an MCP error.** `isError` is reserved for a crash of the server. A crash
is answered with:

- a tool result with `isError: true`;
- a fixed text that never repeats the exception's message;
- NO structured content.

That is a crash in a tool. One in a resource read is JSON-RPC `-32603`. A client treats both alike: not
retryable, nothing to speak.
Section 11 lists which failures are HTTP statuses, which are JSON-RPC errors and which are envelopes.

**The contract version** is the integer `CONTRACT_VERSION = 1`.

- It is stamped into every envelope.
- `node_hello` announces it as `contract_min..contract_max`.
- Changes inside a version are additive: a new optional field, a new reason code, a new tool.
- A client must ignore fields it does not know. It must tolerate reason codes it does not know, and treat
  an unknown reason by its `status`.
- Any other change raises the version. The server then serves N and N-1.
- While only version 1 exists, the server stamps `1` everywhere.
- Once a version 2 exists, it stamps `min(its own contract_max, the node's contract_max)`, taken from that
  client's latest `node_hello`. A client that never said hello gets `1`.

### Reason codes

Each code belongs to exactly one status. A code may be added, never renamed or reused.

| Status | Codes |
|---|---|
| `refused` (not allowed) | `scope_missing`, `client_suspended`, `rate_limited`, `tainted_session`, `never_tier`, `out_of_scope`, `too_many_targets`, `too_many_scenes` |
| `refused` (unusable request) | `invalid_arguments`, `unsupported_action`, `unknown_routine`, `idempotency_conflict`, `contract_unsupported`, `outbox_item_unknown`, `unknown_client`, `nothing_to_undo`, `not_undoable`, `name_taken`, `volume_unknown`, `length_not_allowed` |
| `refused` (confirmation failed) | `challenge_unknown`, `challenge_expired`, `challenge_mismatch`, `challenge_rounds_exceeded`, `challenge_mint_limited`, `confirmation_declined`, `confirmation_unsupported`, `policy_changed`, `witness_unavailable` |
| `needs_confirmation` | `soft_confirmation_required`, `witness_required` |
| `unavailable` | `house_unavailable`, `house_not_synced`, `execution_failed`, `history_unavailable`, `audit_unavailable`, `store_unavailable` |
| `partial` | `some_calls_failed` |
| `miss` | `no_match`, `not_recognised`, `not_actionable` |

**A refusal cannot be used to discover what exists.** A target outside the caller's scopes is answered
EXACTLY like one that does not exist.

- The answer is `miss / no_match`, byte for byte. On the fast path it is the silent `miss / not_recognised`
  that EVERY miss of `handle_utterance` gets.
- So `out_of_scope` is never sent to a voice client. It appears in the audit trail and in `policy_explain`,
  where an operator needs the true reason.
- The engine checks scope first, then size, then the NEVER list. So no answer depends on anything outside
  the caller's scopes. A request with ANY target beyond them, a group's members included, is
  `miss / no_match` before anything is counted.
- `never_tier` can only be answered for a target INSIDE the caller's scopes. It names only entity ids the
  caller wrote out itself. A NEVER entity reached through a description ("the hallway lights") is refused
  without being named.
- Ids a caller WROTE OUT are held against the cap before the house is asked at all, existing or not. So a
  list padded with one foreign id cannot tell whether that id exists.
- Timing can still tell fast-path answers apart. The answers are identical byte for byte, but the work behind
  them is not: a sentence that was planned costs one more fsync'd DECISION write than one that was not
  recognised.

`rate_limited` carries `detail: {"retry_after_s": number}`.

## 2. Turn claims in request `_meta` (`domain/calls.py`)

A voice client tells the server about the current turn: was there a wake word, is the session tainted. This
section is for client authors. A claim can only make the server stricter, never more lenient.

The client sends its description of the turn with every tool call it makes INSIDE a turn. Those calls are
`handle_utterance`, `act`, `run_routine`, `undo`, `run_scene`, `save_scene`, `find`, `query`, `weather`,
`location` and every tool of `/household/mcp`. The claim goes in the request `_meta`, under the key
**`io.github.voice-node/turn`**:

```json
{"_meta": {"io.github.voice-node/turn": {
  "session_id": "b1f0c2", "wake_word": true, "tainted": false,
  "sources": ["house"], "transcript": "set the lounge heating to twenty one"}}}
```

The prefix of this key is a fixed string of contract version 1. So is the prefix of the envelope's
`io.github.haso-mcp/envelope` in section 5. Neither names a GitHub account or claims an address.

| Field | Type | Limit | Meaning |
|---|---|---|---|
| `session_id` | string | 1..128 | The client's conversation session. Meaningful only with the client id. It must NOT repeat after a node restart: the taint ledger and the idempotency cache outlive one. |
| `wake_word` | boolean | | The turn began with a wake word the node heard. |
| `tainted` | boolean | | The session has consumed untrusted content. |
| `sources` | string[] | at most 16, each at most 64 | Opaque labels for where the session's untrusted content came from: connector ids (`house`) and tool names (`notes__search`) are both fine. `[]` when clean. The server never interprets them. |
| `transcript` | string | at most 2000 | The verbatim words of the turn. `""` is valid. |
| `media_playing` | boolean, optional | | Media is audible in the room. Can only ADD a soft confirmation. The voice node does not send it yet, so `soft_confirm.when_media_playing` has no effect there |

**Rules.**

- All five required fields must be present, with the right type and within their limits. A boolean is a JSON
  boolean, never `0`, `"yes"` or `null`.
- A `media_playing` that is present must be a boolean.
- Anything else is read as **`tainted: true, wake_word: false`** with no session. That includes an absent key
  and a value that is not an object.
- Unknown extra fields are ignored.
- A claim can only RAISE a tier. `tainted: false` never cleans a session the server already considers
  tainted. Such a claim is logged as `taint.claim.contradicted`.
- The server, not the client, decides from `transcript` whether a value was "stated by the user". That is
  what `stated_maximum` of a clamp looks at.
- The caller's area ALWAYS comes from its key, never from a claim or an argument.
- There is no speaker field. The server ignores identity for every allow, confirm and never decision.
- There is no field for where a turn began either. A turn from a person's phone claims `wake_word: false`,
  since the node heard none. What such a turn may do is decided by the key it comes with (section 7).

**What a tainted or unusable claim causes.**

- `act`, `run_routine`, `undo`, `run_scene` and `save_scene` answer `refused / tainted_session`.
- `handle_utterance` does so only when `wake_word` is false. Even then, only for a sentence it recognised or
  that named an agent scene (section 3.1).
- The exception is a sentence that names a routine. That is `run_routine`'s call, and it is refused as
  `run_routine` is, wake word or not.
- Every tool of `/household/mcp`: a write in a tainted session, a write without a usable claim and, while
  household reads taint, a read without one are `refused / tainted_session`.
- `find`, `query`, `weather`, `location`, `node_hello`, `outbox_ack` and resource reads are never refused for
  taint.

`wake_word: false` or `media_playing: true` on a KEY_ALONE action adds a SOFT confirmation (section 5), unless
the owner switched that trigger off in policy.yaml's `soft_confirm` (section 8). A routine with its own
question (`ask`, section 8) asks it whatever the claim says.

**Calls outside a turn.** A node's own code makes some calls outside any turn: `node_hello`, `outbox_ack`,
every resource read and `tools/list`. These normally carry NO claim.

- The server reads a missing claim as the unusable claim above. That changes nothing for these entry points.
- It is NOT an event worth a warning. With no session id there is no session to taint. So nothing is logged
  at `warning` and no taint metric is raised.
- The five actuating tools (never a dry run), `save_scene` and every tool of the household mount fold a claim
  into the server's taint ledger. `find`, `query`, `weather`, `location`, `node_hello`, `outbox_ack`, resource
  reads and the operator tools do not.

## 3. Tools (`domain/calls.py`, `ports/application.py`)

This section starts with the rules every tool shares: idempotency, a call sent again, dry run, arguments and
spoken forms. Sections 3.1 to 3.3 then describe each tool, mount by mount.

**The idempotency key.** Every actuating tool takes an `idempotency_key` (1..128 characters).

- The client's harness chooses it, never a model.
- The same client, key and arguments within 60 seconds return the stored result (`detail.replayed: true`)
  and call nothing.
- The same key with other arguments is `idempotency_conflict`.
- The key is IDENTICAL in every round and retry of one call. It differs between any two calls, across a
  restart of the node too. The server checks only its length.
- Only actions that EXECUTED, or may have, are stored. A refusal or a miss is evaluated again. A run in which
  every call failed is not stored either, but the executor still replays it for 60 seconds: the same key gets
  the same failure and nothing is sent. To really try a failed action again, use a NEW key.
- Only `handle_utterance`, `act`, `run_routine`, `undo` and `run_scene` take a key. No other tool does, and
  sending one is `invalid_arguments`.
- So nothing protects the five household writes (section 3.3) of a client that is not asked first. Sent again
  after a lost answer, a note, an item, a push or a spoken sentence happens twice. A program never retries
  them by itself.

**A call sent again because its answer was lost.** This is the same client, key and arguments, with NO
`requestState`. The server answers it from an answer memory.

- The memory is looked at right after admission. Authentication, suspension, scope and the rate limit apply,
  and are charged, as for any call.
- It is looked at BEFORE anything is resolved, recognised, put to policy or asked. So, whatever tier the
  action was in, nobody is asked to confirm, or to press, a second time for something that is done. On the
  fast path, a sentence is not recognised again on the state its own first run left.
- The answer is the FIRST answer, its `say` and `detail` included, with `detail.replayed: true`.
- The trail gets the call's ordinary `tool_call` record, marked `replayed: true`. There is NO second
  `decision` or `execution` record (section 9).

What the memory stores:

- the final answer of a call in which at least one entity EXECUTED (`ok` or `partial`), or may have: its
  call was sent and ran out of time, or the connection to Home Assistant was lost under it;
- for 60 seconds from the moment the run was dispatched;
- in memory only (a restart forgets it);
- at most 256 answers (the one not asked for the longest goes first).

What it never stores, so policy evaluates it again: a refusal, a miss, a run in which nothing can have
changed, and a dry run. Of these the run in which nothing can have changed is still replayed by the executor
for 60 seconds under its own key ("The idempotency key", above). A dry run is never ANSWERED from it either.

Three more cases:

- The same key with other arguments, or on another tool, is `idempotency_conflict` at once. That comes
  before policy and before any question.
- Another client's identical key is its own.
- A call whose CALLER HUNG UP goes on, and its answer is stored when the run ends. Its repeat waits for
  that run and gets that answer. So a client whose own time limit was too short starts the call over, and
  the person is not asked to confirm what is being done already. The executor's own replay of that run
  still guarantees that nothing runs twice in the 60 seconds.
- A run may take longer than the 60 seconds: many lights, on a hub that answers slowly. Whoever sent the call
  again BEFORE it ended still gets its answer, whatever that was. Sent again after both, it is a new call.

**Dry run.** `act`, `run_routine`, `run_scene` and `handle_utterance` take an optional boolean `dry_run`
(default `false`). It lets a client replay recorded conversations against another language model or prompt,
and compare what each WOULD have done to the house.

With `dry_run: true` the server does everything up to the point of acting: authenticate, scope, rate limit,
resolve, recognise, policy, clamps. Then it STOPS:

- nothing is sent to Home Assistant;
- no challenge is opened, and no witness is asked for;
- nothing enters the idempotency cache;
- nothing is left for `undo`.

What the answer holds:

- The `status` and `reason` a real call would have had, NO `say` (a dry run is silent), and
  `detail.dry_run: true` whatever the status.
- A confirmation that would be asked is reported as `ok` with `detail.would_need`, because nobody is waiting
  for one.
- `ok` carries `{"dry_run": true, "services": ["light.turn_on"], "would_change": [entity_id],
  "would_need"?: "soft" | "witness", "count"?: int, "clamped"?: {...}}`, plus `"intent"` on the fast path.
- For `run_routine`, and for a sentence that names a routine, it carries `"routine"` and no `would_change`: a
  routine's script is not the caller's to know. A run with a length carries `"for_minutes"` as well, and one
  whose length is not allowed is `refused / length_not_allowed`, as the real call would be.
- For a scene's run it carries `"scene"` beside `would_change`.

Why it is safe:

- It can only REDUCE what a call does, which is why a plain argument may carry it. A node's harness sets it.
  A model must never be able to: strip it from the schema a model sees.
- It READS the server's view of the session's taint and writes nothing to it. So replaying any number of
  recorded sessions, tainted ones included, leaves the live sessions of that client as they were.
- It reveals nothing a real call would not. Out of scope is still answered exactly like not found. A tainted
  session is still `tainted_session`. The same rate bucket is charged.
- With `would_need: "witness"`, `would_change` holds only the entity ids the caller named itself, and
  `count` says how many would change. A real call speaks that count and names nothing before the button is
  pressed. What the key could change alone (`ok` and `would_need: "soft"`) is listed in full, as a real call
  lists it in `changed`.
- It opens no confirmation round and continues none. A `requestState` was sealed for a real call's
  arguments. So with `dry_run: true` it does not fit, and is rejected like any state that does not fit
  (JSON-RPC `-32602`, section 5).

How it is audited: as a `decision` record and a `tool_call` record, both with `dry_run: true`, and NO
`execution` record (section 9). A dry run refused at the door, or a `handle_utterance` dry run that misses,
leaves the `tool_call` record alone, still marked. An `act` or `run_scene` that misses writes its `decision`
record (`refused / no_match`) as a real call does.

**Arguments.** The schemas below are published as each tool's `inputSchema`, word for word.

- The SERVER validates arguments itself, after authentication.
- A call that breaks a schema or a limit gets an ordinary result, `refused / invalid_arguments`. So does a
  text that holds half of a Unicode character (a lone surrogate, `\ud800`), which JSON can write and Home
  Assistant cannot read.
- That answer never repeats the offending value. It is charged to the tool's rate bucket and audited like
  any other call.
- Every schema has `additionalProperties: false`, so an unknown argument is `invalid_arguments` too.

**What is NOT published.**

- No tool has an `outputSchema`. An SDK client re-validates structured content against it, and would raise on
  the first additive field.
- No schema uses the `x-mcp-header` annotation. So no argument value, and no part of a transcript, is ever
  mirrored into an `Mcp-Param-*` request header.
- The server ignores every request `_meta` key it does not know.
- It answers `application/json` or `text/event-stream`, as the SDK decides.

### Spoken forms

Some reads put a value's WORDS beside the value, for a voice client's language model to say as given. A model
told `06:58` might say "seven minutes to seven"; the words stop that. This part is for client authors.

**How it looks.** A read whose `detail` holds a measured value, a moment or a length of time carries an
object `spoken`. It sits in the same JSON object as the values. It maps the NAME of a field beside it to that
value said aloud:

```json
{"state": "20.3", "unit": "°C", "spoken": {"state": "twenty and a half degrees"}}
```

- No value, and no other field, changes. A client that knows nothing of `spoken` reads what it always did.
- `spoken` is OMITTED when none of the object's values has words. So is a field of it whose value has none.
- It is text for the client's language model to read out. It is NOT `say` (server-authored text a client
  speaks itself), and never takes its place.
- The tools that carry it are `find`, `query`, `weather` (section 3.1) and `agenda` (section 3.3). Each says
  so in its description.

What is said, in British English (`en-GB`, policy.yaml's `spoken`, section 8; the only language so far):

| Value | Said | Examples |
|---|---|---|
| a temperature, `°C` or `°F` | to the half degree (`°F`: the whole degree), "minus" below zero; Celsius is plain "degrees" | 21.3 °C "twenty-one and a half degrees"; -0.4 °C "minus half a degree"; 70.4 °F "seventy degrees Fahrenheit" |
| a share, `%` | a whole number, "per cent" | 48.5 "forty-nine per cent" |
| power, energy and other readings in a unit of a fixed table (`W`, `kW`, `Wh`, `kWh`, `V`, `A`, `lx`, `ppm`, `µg/m³`, `hPa`, `mbar`, `dB`, `km/h`, `mph`, `m/s`, `kn`, `ft/s`, `mm`, `cm`, `in`, `kg`, `L`, `m³`) | British numbers, in the decimals the unit is said in (`kW`, `kWh`, `A`, `m/s`, `mm`, `in`, `kg`, `L`, `m³`: one; the rest: none), the unit in the singular for exactly one | 1250 W "one thousand two hundred and fifty watts"; 0.5 kWh "nought point five kilowatt hours"; 105 W "one hundred and five watts" |
| a reading in a unit of time (`s`, `min`, `h`, `d`), and `how_long_on`'s `seconds` | seconds under a minute, minutes under an hour, hours and minutes under a day (a quarter, a half and three quarters by name), then days and hours | 5400 s "an hour and a half"; 8100 s "two and a quarter hours"; 4020 s "an hour and seven minutes"; 0 "no time at all" |
| a time of day | as a clock is read aloud: past the hour up to half past, "to" the next hour after; "quarter" and "half"; "minutes" unless the number is a multiple of five; then "in the morning" (before 12), "in the afternoon" (12 to 17), "in the evening" (17 to 22), "at night"; twelve is "midday" or "midnight", which take no part of the day ("ten to midday", "five past midnight"), and 12:01 to 12:30 are "past twelve in the afternoon". Seconds are left out, as a clock shows them | 06:58 "two minutes to seven in the morning"; 16:45 "quarter to five in the afternoon"; 22:00 "ten o'clock at night" |
| a day | "today", "yesterday", "tomorrow", else its weekday and date, and the year when it is not this one | "Sunday the sixth of December"; "Friday the first of January twenty twenty-seven" |
| a moment (a day and a time) | the day, "at", the time, in the house's time zone | "tomorrow at two minutes to seven in the morning" |

**What gets no words.** None is ever guessed.

- A number with no unit, or in a unit the table does not hold.
- A number that is not finite, or is a billion or more.
- A time or a day, unless the owner wrote a time zone (section 8). The zone is policy.yaml's
  `spoken.timezone`, else its `weather.timezone`. With neither, no moment and no day gets words, since a time
  said in the wrong zone is worse than none; a bare time of day, which has no zone, still does.
- Anything at all with `spoken: {language: none}`: then no answer carries `spoken`.

**Which zone.** A `weather` answer says its times in `weather.timezone`. An `agenda` says its events in
`calendar.timezone` (section 12). Those are the zones their days are days of. "today" is the day of the call
in that zone.

### 3.1 Mount `/voice/mcp`

The voice mount is where a voice node acts on the house and reads it. Each tool below has its own heading, its
input schema first.

**Which tools a key sees.**

- Tools a key's scopes do not open are hidden from `tools/list`. They answer "unknown tool" (JSON-RPC
  `-32602`).
- So is a tool that can do nothing. `run_routine` is listed only when policy.yaml declares at least one
  routine, because a model that is shown the tool calls it, with a routine it made up. With `routines: []`
  it is not listed for any key, and a call to it is answered as any unknown tool is. The same holds for ONE
  key whose own `clients[].routines` leaves it no routine (section 7).
- Listed, the description of `run_routine` names every routine of policy.yaml that there is for the caller
  (`run_routine`, below). So no client has to.
- For a client with `confirm` (section 7), the description of each tool it covers says: "The server asks the
  person before it runs: do not ask them yourself first." With `routines` that is `run_routine`; with
  `always` also `act`, `undo` and `run_scene`, and the five writes of the household mount (section 3.3).
- `weather` is listed only when policy.yaml has a `weather` key, and `location` only when it has a
  `location` key.
- `run_scene` and `save_scene` are listed only when policy.yaml has an `agent_scenes` key (section 8). The
  description of `run_scene` names the agent scenes THIS caller may see.
- A key of another kind than `voice`, and a suspended client, are turned away with HTTP 403 before any tool
  is reached.

#### `handle_utterance` — scope `house:act`, harness-only (never declare it to a model, never feed it model output)

```json
{"type": "object", "required": ["text", "idempotency_key"], "additionalProperties": false,
 "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 500},
                "language": {"type": "string", "maxLength": 35, "default": "en-GB"},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
                "dry_run": {"type": "boolean", "default": false, "description": "answer what WOULD happen and run nothing; set by the harness, never by a model"}}}
```

This is the fast path. The node's harness sends what the person said. The server plans a house action from
it, or answers a silent miss so that the words can go on to the node's language model. A sentence is tried in
this order:

1. Does it name a routine WHOLE? Then it is that routine's `run_routine` call.
2. Does it name an agent scene WHOLE that the caller may see? Then it is planned as that scene's run.
3. Otherwise Home Assistant is asked to recognise it.

**A sentence that names a routine** is not recognised. Before anything else, a `text` that names a routine
of policy.yaml WHOLE becomes that routine's `run_routine` call. This holds for a client whose key opens that
tool. Any other client's sentence goes on as below, as every sentence does.

A text names a routine in one of three ways, looked for in this order:

- by the routine's id said as words, every run of `_`, `.`, `+` and `-` a space (`good_night` is "good
  night");
- by one of its `phrases` (section 8);
- by one of the phrases of its `length` (section 8), with a length of time where the phrase has `{length}`.
  "Turn off the fountain for the next six hours" is then the call with `for_minutes` 360. How a length is said
  is below.

A routine outside the client's own list (`clients[].routines`, section 7) is named by no sentence of that
client. The sentence goes on as below, as one that names nothing.

Both sides are compared after Unicode NFKC, case folding and `’` (U+2019) read as `'`. Every other
punctuation mark and every space is left out. So "Goodnight." and "Good night!" name `good_night`, and "good
night everyone" names nothing. `language` plays no part.

A text that names nothing as it was said is compared once more without its polite words:

- at the front "please", "can you", "could you" or "would you", or "please" with one of the others in
  either order;
- at the end "please".

They are whole words, whatever punctuation hangs on them. So "Could you please, good night?" names
`good_night`. "Please" alone names nothing, and neither does "good, please, night". No other word is left out
("I want", "for me"). A name is compared as policy.yaml has it: a phrase that begins with "can you" is found by
its own words. Home Assistant's recogniser skips the same words. The name of an agent scene is compared as it
was said.

**A length of time in a sentence** is read from the words as they were said:

    [the next | next] amount unit [[and] amount smaller-unit]

- A unit is minute, min, hour, hr, h, day or week, or its plural. "6h" and "90min" are read as two words.
- An amount is a number in digits, a point allowed ("1.5 hours"); a half, a quarter or three quarters written
  as one character ("½ hour", "1½ hours"); one to ninety-nine in words; "a", "an", "half an", "a quarter of
  an", "three quarters of an" or "a couple of"; or a number with "and a half" or "and a quarter" before or
  after the unit ("an hour and a half"). "The next hour" is one hour.
- Punctuation behind the unit or behind that half or quarter is left out: a transcriber ends a sentence with a
  full stop.
- It must come to a whole number of minutes, 1 or more.
- Anything else names no routine, and is never a guess: "a few hours", "6-8 hours", "6", "1.33 hours",
  "another hour", "until six". The sentence goes on, in the end to the language model, which knows the time and
  the conversation.
- The routine's limits are not looked at here. "Turn off the fountain for two weeks" names the routine, and is
  `refused / length_not_allowed` with the limits in its `say`.

From there the call IS that `run_routine` call:

- It runs under this call's `idempotency_key` and the digest of its `text` and `language`. The same key with
  other words is still `idempotency_conflict`.
- It is admitted, charged and decided as `run_routine`. That means WITNESS unless the routine is `key_alone`;
  a soft confirmation when the turn had no wake word or media is playing, or when the client has a `confirm`
  (section 7); the routine's own question, on every run, when it has one (`ask`); and
  `refused / tainted_session` in a tainted session, after a wake word too, since on this mount a script is
  only ever turned on by `run_routine`.
- It is confirmed as `run_routine` is: the client retries this same `handle_utterance` call, as section 5
  says.
- It is answered as `run_routine` is. `say` is the routine's own sentence. `detail` is
  `{"routine", "for_minutes"?, "replayed"}`, with no `intent`. A dry run is as section 3 says.
- It is audited as `run_routine`, its `tool_call` record holding the sentence's `text` (section 9).
- Home Assistant is not asked, and the 12-word limit below does not apply.

**A sentence that names an agent scene** WHOLE (`run_scene`, below) is compared as a routine's name is. A
routine's name is looked for first.

- When the caller may see that scene, the sentence is PLANNED as that scene's run. Home Assistant is not
  asked either.
- Unlike a routine's, the call stays this tool's, from admission to its audit records.
- It is decided as a sentence the house planned. After a wake word a tainted session does not refuse it.
  Without one it is `refused / tainted_session`.
- A scene with a light out of the caller's reach, or with none of its lights left, is the silent
  `miss / not_recognised` that every miss is.
- A sentence that names a scene the caller may NOT see goes on below, as any sentence does. So another room's
  scene takes nothing from a node.
- `detail` is as for `act`, plus `"scene"` (its name) and no `intent`.
- Its `tool_call` record keeps neither the words nor their digest: they are the scene's name, somebody's
  words. The DECISION record names the scene by its id (section 9).

**Every other sentence** is RECOGNISED FIRST, without executing. Then it is treated exactly as `act` on the
resolved entities: policy, the taint rule included, is applied to the resulting plan.

- **Taint.** A tainted session is refused only when the turn had no wake word. And `refused /
  tainted_session` is answered only for a sentence recognised as an actionable house command. A sentence that
  is not is a silent `miss`, whether or not the session is tainted. Otherwise every follow-up sentence of a
  tainted session would be answered "Ask me again after the wake word".
- **Length.** A `text` that is blank once stripped is `invalid_arguments`. A sentence of more than 12 words
  is a silent `miss / not_recognised`.
- **No area named.** A sentence that names neither a place nor a thing ("turn on the lights") needs a client
  whose `anchor` stands in its own area (section 7). For other clients it is a silent miss. One that names a
  thing and no place is planned for any client: the match in the caller's room, else a match in one single
  other area. After a miss the client's language model calls `act` instead, where an absent area means the
  caller's own room.
- **The whole house.** "Turn off all the lights" and "turn the lights off everywhere" mean every light Home
  Assistant offers, not those of the caller's room. Policy places each of them, as for `act` with
  `area: "*"`: more than the key-alone cap ask first, more than the upper cap are refused in words. One light
  outside the key's `areas` (with `areas: all`, one that stands in no room) makes the sentence a silent miss,
  and so does one this server does not know. One light on the NEVER list, in any room, makes it
  `refused / never_tier`: "That's something I never control by voice." That is final, so no language model
  gets the words. It is never fewer lights than said, answered as done.
- **Home Assistant down.** While Home Assistant is down the answer is `unavailable` for ANY sentence,
  whatever was said. So a node should let that fall through to its language model like a miss, instead of
  speaking it on every turn.
- **Out of time.** The sentence was sent to the house, no call was accepted, and at least one was never
  answered: it ran out of time, or the connection was lost under it. The house may have done it. So the
  answer is `partial / some_calls_failed`, which is final, with `changed` empty and the words of
  `execution_failed`: "I tried, but it didn't respond." It is never `unavailable`, which a node hands to its
  language model: the model would ask again under a key of its own, and skip a second song. This holds for a
  sentence that names a routine or a scene too. A sentence Home Assistant refused did nothing, and is
  `unavailable / execution_failed` as before.
- **Whole or nothing.** A plan is the whole of what the sentence meant, or there is no plan.
- **A number that a clamp changed** is SAID, since no model reads this answer: "I've set it to 23, the most I
  may.", "... the least I may.", or, where two targets were given two numbers, "I've set them as far as I
  may.". `detail.clamped` is there as for `act`, whose answer has no words for it.

**Plurals: one more try in the singular.** Home Assistant knows a name only as it is written.

- An English sentence (`language` `en` or `en-...`) that Home Assistant did NOT recognise, and did not take
  for a sentence trigger, is asked ONCE more.
- The second time, its words are made singular as `act` makes them, keeping their letter case and
  punctuation: "Turn off the Lounge Lamps" is asked as "Turn off the Lounge Lamp".
- The plan comes from that second answer when it was recognised. Else the first miss stands.
- A recognised sentence is never asked again. Neither is one that holds, as words, a name or alias of an
  entity or area that the singular would lose ("Garden Lights" beside a "Garden Light").
- The second answer is held to more than the first, or the first miss stands:
  - When the sentence names no place, every target must be in the caller's own room. It is never "one clear
    place" elsewhere: a client without an anchor still misses "turn on the lights".
  - A target reached only by a one-word name ("lamps" for an entity aliased "Lamp") must have no other entity
    of its room holding that word in a name or alias ("Table Lamp", "Lounge Lamp Power"). The plural may mean
    them all.

**Colours and whites.** A `HassLightSet` sentence may give lights a colour (its `color` slot, a colour name)
or a white (its `temperature` slot, in kelvin).

- Such a sentence plans `set_light` (`act`, below), with the brightness it also says.
- The rules of `act` apply exactly: each light is sent what it can take, and the answer says what one could
  not.
- A colour this server does not know (black included), or a temperature or brightness that is no number, is
  a silent miss. A plan is the whole sentence or nothing.
- A `HassLightSet` with a brightness alone is `set_brightness`, as before.

**The answer.** `detail` is as for `act`, plus `"intent"` (the matched Home Assistant intent). Reasons: every
reason of `act` except `no_match`, plus `not_recognised`, and those of `run_routine` for a sentence that
names a routine.

**Every miss is the same, and silent.** EVERY miss of this tool is answered `miss / not_recognised`, SILENT
(no `say`). That covers:

- nothing recognised;
- not an actionable house command;
- nothing left after filtering;
- a target of a domain the fast path does not plan;
- targets that are neither in the caller's room nor in one single other area;
- targets outside the caller's scopes.

A planner knows no scopes, so its own reasons would tell a caller which names exist anywhere in the house. Why
a sentence missed stays in the `fast_path.planned` log event, in the DECISION audit record and in
`policy_explain`.

#### `act` — scope `house:act`

```json
{"type": "object", "required": ["action", "targets", "idempotency_key"], "additionalProperties": false,
 "properties": {
   "action": {"enum": ["turn_on", "turn_off", "set_brightness", "set_light", "set_temperature",
                       "set_hvac_mode", "set_volume", "mute", "unmute", "media_play", "media_pause",
                       "media_stop", "media_next", "media_previous", "open", "close", "stop",
                       "set_position", "start", "return_to_base"]},
   "targets": {"type": "object", "additionalProperties": false, "minProperties": 1, "properties": {
     "entity_ids": {"type": "array", "maxItems": 64, "items": {"type": "string", "pattern": "^[a-z0-9_]+\\.[a-z0-9_]+$"}},
     "area": {"type": "string", "description": "an area name, alias or id; \"*\" means the whole house; absent means the caller's own room"},
     "domain": {"type": "string", "description": "the kind of thing: light, scene, climate, media_player, cover or vacuum; give it whenever you can"},
     "name": {"type": "string", "description": "an entity's name or alias, in any case; when none is named exactly so, its English plural or singular matches too"}}},
   "value": {"type": ["number", "string"]},
   "unit": {"type": "string"},
   "light": {"type": "object", "additionalProperties": false, "minProperties": 1, "description": "how the lights should look, with set_light only, which needs it; each light takes what it can, and the answer says what one could not", "properties": {
     "brightness": {"type": "number", "description": "percent, 0 to 100"},
     "color_temp": {"type": ["number", "string"], "description": "a white, in kelvin (2700 is warm, 6500 cool), or the word warm, neutral or cool; given with color, it is what a light that cannot show the colour takes instead"},
     "color": {"type": "string", "description": "a colour: a CSS colour name such as red, orange or deepskyblue, or #rrggbb"}}},
   "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
   "dry_run": {"type": "boolean", "default": false, "description": "answer what WOULD happen and run nothing; set by the harness, never by a model"}}}
```

`act` changes the house: one action on a set of targets. The client's language model calls it, for example
when the fast path missed. Policy decides on the entities the targets resolve to.

**What `set_light` sends.** `set_light` sets how lights LOOK in one call. So a mood of a room is one call per
group of lights, not one per number. For example:

```json
{"action": "set_light", "targets": {"area": "lounge", "domain": "light"},
 "light": {"brightness": 30, "color": "orange", "color_temp": "warm"}, "idempotency_key": "lounge-node-0042"}
```

`light` holds any of these:

- `brightness`: percent.
- `color_temp`: a white of that colour temperature, in kelvin. Also the words `warm` (2700), `neutral`
  (4000) and `cool` (6500), in any case.
- `color`: a CSS colour name, as Home Assistant knows them, in any case and with any spacing ("Dark Orange"
  is `darkorange`); or `#rrggbb`. Never black, which a light cannot show.

The arguments are strict:

- `set_light` takes no `value` and no `unit`.
- `light` goes with no other action.
- Anything else in `light` is `invalid_arguments`, which never repeats what was written.

Every light is switched on (`light.turn_on`). It is sent only what its own `supported_color_modes` can take:

- a brightness: in any mode but `onoff`;
- a colour: only in a colour mode (`hs`, `xy`, `rgb`, `rgbw`, `rgbww`). Never to a light that can only change
  its white, which Home Assistant would turn into a colour temperature no clamp bounded;
- a colour temperature: in `color_temp`, or in a colour mode, where Home Assistant shows the nearest colour.

Two special cases:

- A light whose modes the mirror cannot read is sent the brightness alone, as `set_brightness` would be.
- Given BOTH a colour and a colour temperature, a light that shows colours takes the colour. One that can only
  change its white takes the colour temperature. In words: "orange, and warm white where orange cannot be
  shown".

What a light could not take is not sent, and not refused either:

- It is named in `detail.left_out`: the entity id and the parts it could not take, `["color", "color_temp"]`.
  A part the light was only ever given as the other's stand-in is not named.
- The answer SAYS so, in a fixed sentence that counts and never names: "Done, but that light can't take the
  colour.", "Done, but 2 of those lights can't take the colour temperature.", "Done, but those lights can't
  take all of that."

Every part is still held to its range, after the clamps, whether it is sent or not. A brightness outside
0..100, or a colour temperature outside 1000..10000 kelvin that no clamp brought inside, is
`unsupported_action` for the whole call.

**What `targets` means.**

- Written-out `entity_ids` are taken as written, and so is a written-out `domain`. Policy sees, and refuses,
  exactly what was asked for.
- A selector that only DESCRIBES (a `name`, an `area` or both, with no ids and no `domain`) means the entities
  the `action` can act on. "The kitchen" switched off is the kitchen's lights. It is never the sensors, the
  firmware `update`, the restart `button` or the same-named `switch` twin that a real room also holds. None
  of those counts toward the entity caps.
- A scene is meant only by its `name` or by `domain: scene`, never by its room alone.
- A description may match nothing the action can act on ("open the kitchen counter"). Then what it matched is
  judged as it is, and refused (`unsupported_action`, or `never_tier`). So it never reads as absent.

**How a `name` and an `area` are matched.**

- A `name` is an entity's name or one of its aliases, in any case and with any spacing. The name is the whole
  one that Home Assistant shows. Where the owner typed a shorter one ("Floor Lamp", shown as "Bulb 3 Floor
  Lamp"), that counts as an alias, unless it only says what the thing is ("Light").
- EXACT FIRST. A plural or singular is tried only when no entity of the selector's room and `domain` is called
  exactly so. Then a name said in the English plural or singular of a name or alias matches it too: "lounge
  lamps" finds "Lounge Lamp", and "lounge blind" finds "Lounge Blinds".
- It is always the whole name, never one word of it: "blind" alone does not find "Lounge Blinds".
- Every entity the singular joins is a target, exactly as every exact match is, and is counted toward the
  caps.
- A name of ONE word made singular matches nothing at all when another entity of the room and `domain` holds
  that word in a name or alias the singular did not join. "lights" beside a "Light" and "Under Cabinet
  Lights" may mean them all. So it is `miss / no_match`, as before, never the one "Light".
- An `area` is matched the same way: its name or an alias exactly, then its id, and only then the singular of
  a name or alias. "bedrooms" finds no area beside a "Bedroom" and a "Guest Bedroom".
- This only FINDS a name. Policy decides on the entities found as on any others. An entity outside the
  caller's scopes is `miss / no_match`, however it was named.

How a name is made singular: both sides, word by word, by English rules only, and only words of four letters
or more.

- `ies` becomes `y` ("batteries").
- `es` goes after `ss`, `sh`, `ch`, `x` or `z` ("glasses", "switches", "boxes").
- Any other final `s` goes ("lights").
- A word stays as it is when it ends in `ss`, `us` or `is` ("glass", "status", "axis"), or holds anything but
  letters ("what's", "tv2").

**Tier behaviour**, decided on RESOLVED entity ids:

| Tier | When | What happens |
|---|---|---|
| - | more WRITTEN-OUT ids than `limits.witness_max_entities` of policy.yaml (12 by default) | `refused / too_many_targets`, before the house is asked. Checked first: it depends only on what the caller wrote. The schema's `maxItems` of 64 is only the highest cap any policy can state |
| - | any target outside both of the client's scopes | `miss / no_match`, exactly as if it did not exist. Checked second. |
| - | more resolved entities than that cap, counted as section 8 says | `refused / too_many_targets`; the resolver never truncates. Checked third, after scope, so a group padded with one id cannot tell whether that id exists |
| NEVER | any target on the NEVER list | `refused / never_tier`, for every client |
| KEY_ALONE | every target inside the client's `key_alone` reach of clients.yaml: the areas it lists (or `all`), narrowed by `domains` when given, and its `shared` entities (section 7). That need not be the client's own room. At most `limits.key_alone_max_entities` entities (6 by default; a client's own `key_alone.max_entities` can lower it), a key-alone service (lights, audited scenes, media transport and volume, climate set-point), for volume, set-point and a light's colour temperature a CONFIGURED clamp the value is brought inside (`set_color_temp` for the white of `set_light`), and a colour only where policy.yaml says `colors: {key_alone: true}` | runs at once; or a SOFT confirmation when the turn had no wake word or media is playing (each unless `soft_confirm` switches it off) |
| KEY_ALONE, asked | every target key-alone as above, MORE of them than the key-alone cap and at most the witness cap (never more than 32), a client with NO witness set up, and `limits.many_without_witness: ask` (the default) | a SOFT confirmation that says how many ("That's 11 things at once. Shall I go ahead?"); after the yes it runs on the key alone and is audited like any soft-confirmed action. A client that HAS a witness is not asked: it needs the press, as below |
| WITNESS | another area inside the witness scope, more entities than the key-alone cap and at most the witness cap (7 to 12 by default), covers, vacuum, climate mode, anything labelled `haso_witness`, or a scene that sets such a thing, a volume, set-point or colour temperature for which policy.yaml has NO clamp, and a colour a light would be sent where policy.yaml does not open colours to the key alone | a WITNESS challenge; `witness_unavailable` when the client has no usable pinned witness, in words that say why (section 1). A spoken yes never opens this row, whatever `many_without_witness` says |
| - | a tainted session | `refused / tainted_session` ("ask me again after the wake word") |

`detail`:

| Status | Shape |
|---|---|
| `ok`, `partial` | `{"changed": [entity_id], "failed": [entity_id], "replayed": bool, "clamped"?: {"clamp_id": str, "requested": number, "applied": number}, "left_out"?: {entity_id: ["brightness" \| "color_temp" \| "color"]}, "volume_unknown"?: [entity_id]}`; `left_out` only for a `set_light` a light could not take all of, `volume_unknown` only for an `unmute` that sent a player that cannot mute nothing, and then an `ok` says so (above). `clamped` is the FIRST adjustment only: with several targets under different clamps, or a `set_light` whose white and brightness were both bounded, others were made that it does not list |
| `ok` of a dry run | `{"dry_run": true, "services": [str], "would_change": [entity_id], "would_need"?: "soft" \| "witness", "count"?: int, "clamped"?: {...}, "left_out"?: {...}, "volume_unknown"?: [...]}`; `clamped`, `left_out` and `volume_unknown` only without `would_need`: a dry run that would be asked about does not say what would be bounded or left out; with `"witness"`, `would_change` is only what the caller named itself and `count` is how many would change (section 3, "Dry run") |
| `needs_confirmation` (only in the result `_meta` of a confirmation round, section 5) | `{"kind": "soft" \| "witness", "expires_in_s": whole seconds, never negative}` |
| `refused / never_tier` | `{"blocked": [entity_id]}`: only ids the caller named itself; absent otherwise |
| `refused / too_many_targets` | `{"limit": 12}`: the witness cap in force (not how many matched: that would count what the caller may not see) |
| `refused / rate_limited` | `{"retry_after_s": number}` |
| others | absent |

**Unavailable targets.** `failed` also holds a target whose state is `unavailable`, and one that has no state
yet because Home Assistant is starting.

- Home Assistant would accept the call and do nothing. So the server sends nothing for it, and never reports
  it as changed.
- The EXECUTION audit record lists it under `failed_ids`, and the log as `error_code: entity_unavailable`.
- A state of `unknown` still runs.
- When it was the only target, the answer is `unavailable / execution_failed`.

One Home Assistant call may take 10 seconds. A slow hub's late answer is a success, and is remembered for
`undo`.

**`value` and `unit`.** `unit` is optional. It is checked, never converted.

- A spelling of percent goes with `set_brightness`, `set_volume` and `set_position`.
- A temperature unit goes with `set_temperature`, whose value is always in the house's own unit.
- A unit of another dimension is `unsupported_action`.
- `set_light` takes neither `value` nor `unit`: the units of `light` are its own (percent, kelvin).

**`mute` and `unmute` of a player that cannot mute.** Some media players take a volume and cannot mute.
Home Assistant's Apple TV integration, for one, never sets `VOLUME_MUTE` (8) in `supported_features`, for
a HomePod or an Apple TV alike. For a `media_player` that sets `VOLUME_SET` (4) and not `VOLUME_MUTE`:

- `mute` is `media_player.volume_set` with `volume_level` 0. The server remembers the volume the player
  had just before, as its mirror showed it.
- `unmute` sets that volume back, and forgets it. A player that says a volume above 0 by then was set by
  somebody since: `unmute` leaves it at that volume (inside the clamps, as any), and forgets the kept one all
  the same. An `undo` of the mute puts back the volume from before it.
- With no volume remembered, `unmute` sends that player nothing, and the other targets go ahead:
  - The answer names it in `detail.volume_unknown`, and says so: "Done, but I don't know what volume one
    of them was at. Tell me a volume." ("2 of them were", for two). It is not in `detail.changed`.
  - When that leaves nothing to send at all (such a player was the only target, or all of them were such
    players), the request is `refused / volume_unknown`: "I don't know what volume it was at. Tell me a
    volume."
  - `set_volume` with a number sets it, as ever.
- Both are decided exactly as `set_volume` is. The key alone needs a `set_volume` clamp (else the witness,
  `no_clamp`), and the clamps bound the volume set back as well. It is a number nobody said, so a clamp's
  `stated_maximum` never applies to it.
- Every other player keeps `media_player.volume_mute`. One `act` over an area may send both services.
- A player an `unmute` sends nothing raises no tier and is in no confirmation: the question, and what its
  `yes` or press approves, are the targets that are sent something. It still counts toward the caps.

What is remembered:

- The volume of at most 64 players, the oldest dropped first. It is in memory only: a restart forgets it.
- A `mute` whose call was sent and never answered counts: the player may be silent all the same.
- A `mute` of a player whose volume the mirror could not read remembers nothing, and forgets what was
  remembered. A `mute` of a player at 0 already keeps it.
- Any other volume this server sets on the player forgets it: `set_volume`, `unmute`, or an `undo` that
  puts a volume back. It does so once Home Assistant has accepted it. An `unmute` that was never answered may
  not have arrived, so it can be asked again.
- What the memory made of each run is logged as `muting.remembered` (`docs/TELEMETRY.md` section 3).

`policy_explain` on the operator mount reads the same memory. The command `haso-mcp policy-explain` is a
process of its own: it remembers no volume, so it gives such a player of an `unmute` the rule
`volume_unknown`.

An `act` that resolves to nothing still writes a `decision` audit record: outcome `refused`, reason
`no_match`, no entity ids.

Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `tainted_session`,
`never_tier`, `too_many_targets`, `unsupported_action`, `volume_unknown`, `idempotency_conflict`,
`no_match`, every confirmation code, `house_unavailable`, `house_not_synced`, `execution_failed`,
`audit_unavailable`, `some_calls_failed`.

#### `run_routine` — scope `house:act`

```json
{"type": "object", "required": ["routine", "idempotency_key"], "additionalProperties": false,
 "properties": {"routine": {"type": "string", "description": "a routine id declared in policy.yaml"},
                "for_minutes": {"type": "integer", "minimum": 1, "maximum": 10080, "description": "How long, in MINUTES (6 hours is 360), only for a routine marked [.. min] and only when a length was said."},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
                "dry_run": {"type": "boolean", "default": false, "description": "answer what WOULD happen and run nothing; set by the harness, never by a model"}}}
```

`run_routine` runs one of the owner's routines: a script that policy.yaml declares.

- Tier: WITNESS, unless policy.yaml marks the routine `key_alone: true`.
- On this mount, scripts are reachable ONLY this way. `act` never yields a script call. A sentence that names
  a routine reaches it as this call (`handle_utterance`, above). The one other script the server starts is
  the speech script household.yaml names, for `say_in_room` on the household mount (section 3.3).
- `detail`: `{"routine": str, "for_minutes"?: int, "replayed": bool}`. `say` is the routine's own sentence.
- Reasons: as `act`, plus `unknown_routine` and `length_not_allowed`.
- A routine the client's own list leaves out (`clients[].routines`, section 7) is `unknown_routine`, byte for
  byte as an id nobody declared.
- Listed only when there is a routine for the caller (section 3.1).

**A routine that asks first.** A routine with `ask` in policy.yaml (section 8) asks that question before
EVERY run, after a wake word and with nothing playing too. It ADDS a confirmation and lowers no tier.

- A key-alone routine asks it as a SOFT round (`soft_confirmation_required`, section 5) whose question is the
  `ask`, in place of "Shall I go ahead?". A yes runs it once. A no, or no answer before the deadline, runs
  nothing.
- When the turn had no wake word as well, or media is playing, it is still ONE question, the routine's own.
- A routine that needs the button still needs the press: its round is the usual WITNESS round, and its `say`
  is the `ask`, ended as a sentence, then the press prompt (section 5). A yes never stands in for the press.
- A dry run answers `ok` with `detail.would_need` (`"soft"`, or `"witness"`), as for any confirmation that
  would be asked (section 3). Like every dry run it is silent: the question is not said.

**A routine for a length of time.** `for_minutes` is how long, in whole minutes: "turn off the fountain for six
hours" is 360. It is for a routine with a `length` in policy.yaml (section 8), which has its limits there.

- It is always optional. Without it the routine does what it does by itself, and every answer is as above.
- A value that is not a whole number from 1 to 10080 (a week) is `invalid_arguments`: 0, `null`, `"360"`, and
  21600, which is six hours in SECONDS. A length that cannot be read is never taken for none. `360.0` is whole.
- What may not run at all is answered first, as without a length: `unknown_routine` for an id nobody declared
  and for one the client's list leaves out. A length never tells that a routine exists.
- Then `refused / length_not_allowed`, before anything is asked: the length lies outside the routine's limits,
  or the routine takes none. `say` tells which (section 1). It is never bent to fit, and the routine never
  runs without the length that was asked for.
- Then the taint rule and the confirmation, as for every run. Every question names the length (section 1), and
  the yes or the press is for that length alone: it is part of the policy hash and of the arguments' digest.
- The script is turned on with ONE variable, `minutes` (section 8).
- `say` is the one of `length`, and `detail` has `for_minutes`. A `say` that tells until when counts from the
  moment the routine runs, after a yes, in real minutes, and says the end on the house's own clock: "The
  fountain is off until two o'clock in the afternoon."; "... until tomorrow at three minutes past midnight."
  A repeat of the call says the first answer again.

**The description lists the routines.** After the sentences every server publishes, the tool's description
names every routine there is for the caller, in the order of policy.yaml: all that file declares, or those of
the client's own list (`clients[].routines`, section 7). Each is its id and, when the owner wrote one, its
`about` in brackets (section 8). One that takes a length of time has its limits after the id, in minutes. For
Elm Cottage it ends:

`Routines: goodnight (lights out in every room and the heating turned down); welcome_home; restart_home_assistant; fountain_off [15-1440 min] (the garden fountain off for the minutes given, or with none until the morning).`

- Nothing else of a routine is shown: not its script, its tier, its `say` or its `ask`.
- policy.yaml bounds the list: at most 42 routines, 4 of them with a length, ids of at most 64 characters, an
  `about` of at most 100. With the tool's input schema as compact JSON, it stays under 8,000 characters in all.
- policy.yaml is read at start-up. So the description changes with a restart, as the routines do. A client's
  own list is read with clients.yaml, and holds from the next `tools/list` (section 7).

#### `undo` — scope `house:act`

```json
{"type": "object", "required": ["idempotency_key"], "additionalProperties": false,
 "properties": {"idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128}}}
```

"No, undo that." `undo` reverses the CALLER's most recent EXECUTED action (of `act` or `handle_utterance`).
It does so only if that action ran less than 5 minutes ago, and nothing else has been executed for that
client since.

- It takes no target. WHAT is undone is the server's own memory of that CLIENT, whichever of its keys is
  used.
- That memory is in memory only: a restart forgets it.
- So one client can never undo another's action.

**How it works.** Before an approved action runs, the server reads the state of each target from its mirror.
`undo` turns that into an ORDINARY action on the entities that were changed, or may have been (their call ran
out of time, and a slow hub often did it all the same): `turn_on`/`turn_off`, `set_brightness`, `set_light`,
`set_volume`, `mute`/`unmute`, `media_play`/`media_pause`, `set_temperature` or `set_position`.

- It sends that action down the same path as `act`: scope, the NEVER list, clamps, the tier, the taint rule,
  the rate limit, the audit trail. Undo is never a way round policy.
- If the inverse needs a witness, the answer is a confirmation round (section 5).
- If a target has since left the caller's scope, the answer is that of `act` (`miss / no_match`).
- If a target is on the NEVER list, the answer is `refused / never_tier`, naming nothing.
- In a tainted session the answer is `refused / tainted_session`.

**Undoable:**

- lights: on, off, brightness, and the look a `set_light` changed. The look is put back as the light reported
  it: a colour as `rgb_color`, a white as `color_temp_kelvin`, at its brightness. A light that was off is
  switched off again.
- media volume and mute; play and pause of a player that was playing or paused (one that was idle or off has
  no inverse). A `mute` of a player that cannot mute (`act`, above) is put back by `unmute`, which sets the
  volume it had again: the volume `undo` read itself before the mute, as it does for `set_volume`, even when
  another client has unmuted that player since. So a muted area that held both kinds of player, or two such
  players at two volumes, is put back by one `unmute`. An `unmute` of one is put back by `mute` where it was
  at 0, else by `set_volume`;
- a climate set-point;
- a cover (`open`, `close`, `set_position`), put back to the position it had.

A colour or a white is put back through policy like any look: it needs what a `set_light` needs.

**NOT undoable**, answered `refused / not_undoable` ("I can't undo that."):

- a routine, a scene, `set_hvac_mode`, `media_stop`, a skipped track, `stop`, a vacuum;
- an action whose targets were in DIFFERENT states before. Three lights at three brightnesses have no single
  inverse. Lights that were simply all on, or all off, do;
- a target whose state the mirror could not tell: a light that was lit and reported no colour mode, or a
  colour mode without its colour, or, for a `set_brightness`, no brightness; a player that cannot mute and
  reported no volume; a thermostat with no set-point;
- a target that no longer exists;
- a scene that was saved (`save_scene`): it is kept, and only the owner forgets one;
- a household write (`notes_append`, `todo_add`, `todo_done`, `send_to_phone`, `say_in_room`) that was done or
  may have been. It is the client's last action, so "undo that" reverses no older light.

**One level only.** These are answered `refused / nothing_to_undo` ("There is nothing to undo."):

- after an undo;
- after 5 minutes;
- after a restart;
- after an action whose targets were all as asked already, unless it repeats one that was never answered
  (below). One in which every call FAILED is different: it leaves the place to the action before it, which
  `undo` then puts back if it is under five minutes old;
- for a client that has done nothing.

A dry run leaves nothing to undo.

**An action counts from the moment it is sent.**

- While it runs, the answer is `refused / nothing_to_undo`: "undo that" means it, and never the action
  before it. Once it has ended it can be undone, also when the caller hung up meanwhile.
- Of two that overlap, the one asked LAST is the last action, whichever ends first.
- One in which nothing can have changed gives the place back to the action before it.
- A scene that was SAVED counts as an action too, so "undo that" is never the light that was set before it. So
  does a household write.
- One that was never answered may have been carried out, so a person says it again. When that repeat, on the
  same targets, finds everything as asked, "undo that" means what the unanswered one changed. After a repeat of
  an action that was answered there is nothing to undo.

**Repeats.**

- Repeating the SAME `undo` (same key) within the idempotency window (60 seconds) replays the first answer
  (`detail.replayed: true`) and calls nothing.
  If the client did something else in between, the same key is answered `idempotency_conflict`. Nothing is
  undone then either.
- After the window, the same key is answered `nothing_to_undo`, like any other.
- An undo is never run a second time. Of two undos in flight under two keys, the one that reaches the
  executor first runs. The other is answered `nothing_to_undo`. Its approved DECISION record then has no
  EXECUTION record, like a call refused for an idempotency conflict.
- An undo that was refused, or whose run changed nothing, has claimed nothing: another key may still undo.

**The answer.**

- On `ok`, `say` is "Undone." and `detail` is as for `act`.
- A clamp may bound the value that was put back: the old volume or set-point lies outside what policy.yaml
  allows today. Then the answer is `partial / some_calls_failed`, never "Undone.". Its `say` is "I put it
  back as far as I'm allowed to.", `detail.failed` is empty, and the numbers are in `detail.clamped`.
- A target that was `unavailable`, or had no state yet, when the action ran did not change. So it is left out
  of what is put back, and the rest stays undoable.
- There is no `dry_run`.
- Reasons: as `act` (a `no_match` here means a target has left the caller's scope), plus `nothing_to_undo`
  and `not_undoable`.

#### `run_scene` — scope `house:act`. Listed only when policy.yaml says `agent_scenes` (section 8)

```json
{"type": "object", "required": ["scene", "idempotency_key"], "additionalProperties": false,
 "properties": {"scene": {"type": "string", "minLength": 1, "maxLength": 40, "description": "the name of a scene, as listed at the end of this tool's description"},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
                "dry_run": {"type": "boolean", "default": false, "description": "answer what WOULD happen and run nothing; set by the harness, never by a model"}}}
```

An AGENT SCENE is how the lights of one area looked when a person had a voice node keep them (`save_scene`,
below). This server keeps it in its own data directory (section 13). It is never one of Home Assistant's
scenes. `scene` names one as a sentence names a routine (`handle_utterance`, above).

**Running a scene is `act` on each of its lights.** It is decided on the actuation path exactly as `act` is.

- Each light the house still has, found by its rename-proof reference, is one part:
  - `turn_off` for a light that was off;
  - `turn_on` for one that was lit and said no more;
  - `set_light` with its look otherwise.
- Every part is held to scope, NEVER, the labels `haso_witness` and `critical_power`, the clamps, the colour
  opt-in and the service table, as that `act` would be.
- The tier of the run is the strictest of its parts' and of its count. Nothing is trimmed. A scene can never
  do what its lights could not be told directly.
- What a light cannot take of its look is left out and said, as `act` says it. When lights are missing as well
  (below), only the missing lights are said; `detail.left_out` still lists the other.
- A soft confirmation when the turn had no wake word or media is playing, unless `soft_confirm` switches it
  off.
- A witness where a part needs one: "Press the confirm button to set 4 things in the Lounge.", which names no
  scene.
- `refused / tainted_session` in a tainted session.

**Missing scenes and missing lights.**

- A scene that is not kept, and one with any light out of the caller's reach, are both `miss / no_match`,
  byte for byte.
- The house may no longer have some of a scene's lights: removed from Home Assistant, or a reference two
  entities carry. The scene then runs on the lights that remain and SAYS so on `ok`: "Done, but 1 of those
  lights isn't there any more."
- A scene with none of its lights left is `miss / no_match`.

**The answer.** Not undoable: `undo` answers `not_undoable`, since its lights each went to a look of their
own. `detail` is as for `act`, plus `"scene"` (its name) and `"gone"` (how many of its lights the house lost;
absent when none). Reasons: as `act`.

**The description lists the scenes this caller may see**, in quotes, in the order they were first saved. A
caller may see a scene when the house still has a light of it, and the caller may READ every one of those
(inside either of its scopes and on no NEVER list).

- The list is built at every `tools/list`.
- The server cues every listening node to list its tools again whenever the scenes change (section 4).
- The DECISION audit record names the scene by its id.

#### `save_scene` — scope `house:act`. Listed only when policy.yaml says `agent_scenes` (section 8)

```json
{"type": "object", "required": ["name"], "additionalProperties": false,
 "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 40, "description": "what the person called the scene, in a few plain words"},
                "area": {"type": "string", "description": "an area name, alias or id; absent means the caller's own room"}}}
```

"Save this as date night." `save_scene` keeps how the lights of ONE area look. Saying the name later sets them
so again (`run_scene`, or the name said to `handle_utterance`).

- Nothing in the house changes.
- No part of Home Assistant is created or edited: no scene, script or automation.
- What is kept is read from the server's own mirror at the moment the person says yes.

**What is kept:**

- **The area:** the caller's own room, from its key, unless `area` names ONE area (its name, an alias or its
  id, as `act` matches one). One the house does not know, more than one, and `*` are `miss / no_match`.
- **Its lights:** the entities of domain `light` that stand in it, and only those the key may READ.
  - Never a GROUP light: its members stand there themselves.
  - An area with none, an area outside the key's reach included, is `miss / no_match`.
  - More of them than the key-alone cap the client meets (section 8, `limits`; 6 by default) is
    `refused / too_many_targets` with `detail.limit`. A scene keeps at most what a key moves alone, and is
    never trimmed.
- **Each light as Home Assistant reports it:** off; or on, with its brightness (in whole percent of 255,
  and never less than 1: 0 is off) and, in the colour mode it is in, a white (`color_temp_kelvin`) or a
  colour (`rgb_color`), as far as those are reported.
  - Every number is brought inside the owner's clamp of it (`set_brightness`, `set_color_temp`; a pinned clamp
    wins). It is brought to the clamp's `max`, never its `stated_max`: nobody said the number.
  - Every number is also brought inside what a light is ever sent.
  - A light that is `unavailable`, `unknown` or anything but `on` or `off` is left out. With none left, the
    answer is `unavailable / house_unavailable`.

**The name.**

- It is made a phrase as the vocabulary makes a name one (section 4). It must keep the phrase rule, in at
  most 40 characters. Anything else is `invalid_arguments`.
- Names compare as routines' do (section 8).
- A name a routine is said by is `refused / name_taken`, for EVERY client. So is the name of a routine that
  the client's own list leaves out (section 7). Kept under that name, a scene would be offered to everybody
  else who runs the routine, and would look like it.
- A name an agent scene already has REPLACES that scene, which keeps its id, once the question said so. That
  holds only for a scene the caller may see (`run_scene`, above), or one none of whose lights the house has
  any more.
- A name held by a scene the caller may NOT see is `refused / name_taken` too, and nobody is asked. A key
  never overwrites another room's scene. "That name is taken. Choose another." says nothing of what holds the
  name.
- A new scene while policy.yaml's `max_scenes` are kept is `refused / too_many_scenes`.

**EVERY save asks first**, wake word or not. It is a soft confirmation round (section 5) whose prompt names
the area and the scene: "Shall I save the Lounge as date night?", or "Shall I replace date night with the
Lounge as it is now?".

- The challenge is bound as every challenge is: to the client, the tool, the digest of the arguments, the
  lights, and what the question named (the name, the area, the scene a yes replaces).
- Only a yes keeps anything. A no is `confirmation_declined`.
- At the yes the lights are read again. Other lights, or another scene to replace than the question named, is
  `refused / policy_changed`. The looks are taken as they are at that moment.
- A tainted session is `refused / tainted_session` in either round. An injected "keep this" must not become
  a name a sentence later runs.
- There is no `idempotency_key` and no `dry_run`.
- The same yes sent again is `refused / challenge_unknown`, as every used-up confirmation is. For 60 seconds
  its `say` is "Saved." when the scene was kept (section 1).

**The answer.**

- On `ok`: `say` "Saved.", `detail` `{"scene": name, "lights": n, "replaced": bool}`.
- A scenes file that cannot be written within 5 seconds is `unavailable / store_unavailable`, and nothing was
  kept. The write that was left behind does not land later: it stops before it takes the old file's place.
- A voice key cannot delete a scene. The owner does, from the command line (section 13).
- Reasons: `scope_missing`, `client_suspended`, `rate_limited` (the `act_per_minute` bucket),
  `invalid_arguments`, `tainted_session`, `too_many_targets`, `too_many_scenes`, `name_taken`, `no_match`,
  every confirmation code, `house_unavailable`, `house_not_synced`, `store_unavailable`.
- Audited as a `scene` record, `saved` or `replaced`, with the scene's id and its lights, never its name
  (section 9).

#### `find` — scope `house:read`

```json
{"type": "object", "additionalProperties": false,
 "properties": {"query": {"type": "string"}, "area": {"type": "string"}, "domain": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 8, "default": 8}}}
```

A key may READ what is inside its key-alone or witness scope and not NEVER, with three exceptions. A SETTING of a
device (Home Assistant's entity category `config`) that is there only because its area is, is not read by
`find`, `query` or the context documents: a device put in a room brings all its settings along. Name it under
`key_alone.shared`, or label it, to have it read. A diagnostic (a battery) is a reading and is read. Acting is
not changed by this.

Two more things are not read, by `find`, `query`, the context documents or the vocabulary:

- **What tells of a person:** labelled `haso_private`, or of the platform `mobile_app` or `bermuda`. A voice key
  reads one only where its entry names it under `key_alone.shared`. To stand in the key's room is not enough.
- **A light that no request can move:** one that shows a GROUP of switches with a NEVER switch in it, or a group
  whose members cannot be read.

`find` searches the house for entities by name. It returns only entities the key may READ: inside its
key-alone or witness scope, and not on the NEVER list.

- The search runs over those entities ONLY. So a readable match is never pushed out by unreadable ones, and
  `total` never counts something the caller may not know about.
- Unlike `act` and `query`, `find` does not fall back to the caller's room. With no `area`, or `area: "*"`, it
  searches everything the key may read. Of equal matches, the caller's own room comes first.
- An `area` (a name, alias or id) narrows the search to that area. One the house does not know matches
  nothing.

**How the `query` ranks an entity**, by its name or an alias, best first:

1. equal to it;
2. starting with it;
3. holding it;
4. else every word somewhere in its names, its area and its domain.

- Only an entity the query matches in none of these ways is scored again, with the English singular of both
  sides (as `act` makes it, above; any part of a name, so "lamps" finds "Table Lamp").
- Such an entity ranks below EVERY entity the query matched as it was said. "lights" lists "Under Cabinet
  Lights" before a "Light", and "lounge lamps" still finds "Lounge Lamp".
- When it looks for every word, the search leaves out the filler words `my`, `your`, `our`, `the`, `a`,
  `this`, `that`, `of` and `host` (`FILLER_WORDS` in `resolver.py`). So "your IP address" finds what "IP
  address" finds.
- A name that holds a filler word still matches as it was said. A query of nothing but filler words is looked
  for whole.

**Nothing found is an answer, not a refusal:** `ok`, no `say`, and this `detail`:

```json
{"entities": [], "total": 0, "truncated": false}
```

- A node speaks a `say` at once. So a `no_match` would be heard before the model, which may search again,
  gave its own answer.
- Something the key may not read is as absent as ever: the same empty answer, byte for byte.

`detail`:
`{"entities": [{"entity_id", "name", "area": string | null, "domain", "state": string | null, "spoken"?:
{"state"}}], "total": integer, "truncated": bool, "untrusted"?: true}`.
`spoken.state` says a state that is a reading in a unit, a moment, a day or a time of day ("Spoken forms",
section 3).

**`"untrusted": true`** is there when the state of an entity in the answer is WORDS: two or more, with a
letter in them. The key is absent otherwise.

- Home Assistant's own states are one token (`on`, `not_home`), a number, or a date and a time. Several words
  were written by somebody: a stream's title, a parcel notice, or a sentence that is meant for a model.
- The words the owner wrote are marked too (the name of a zone a person is in, an option of a helper): the
  server cannot tell them apart.
- A NAME carries no mark. The names are what this tool is searched by, and nearly all are several words.
- It is a mark for the caller, and taints no session here. A client that keeps a rule about outside text (do
  not write to memory after it) can go by it.

Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `house_unavailable`,
`house_not_synced`.

#### `query` — scope `house:read`

```json
{"type": "object", "required": ["kind"], "additionalProperties": false,
 "properties": {"kind": {"enum": ["state", "last_changed", "when_was", "how_long_on", "min_max_avg", "summary"]},
                "entity_ids": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
                "area": {"type": "string"}, "domain": {"type": "string"}, "state": {"type": "string"},
                "period_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24}}}
```

`query` answers a question about the state or history of readable entities. `detail` is `{"kind": str, "rows":
[row], "total"?: integer}`, one row per readable entity (one per domain for `summary`). One written-out id that
does not exist, or that the key may not read, makes the whole call `miss / no_match`: ask about the others
without it. A description simply leaves out what the key may not read.

| `kind` | Row | Answered from |
|---|---|---|
| `state` | `{"entity_id", "name", "state": string \| null, "unit"?, "spoken"?: {"state"}}` | the mirror |
| `last_changed` | `{"entity_id", "name", "state": string \| null, "last_changed": timestamp \| null, "before_period"?: true, "spoken"?: {"last_changed"}}` | the mirror, and history for what was written within the period |
| `when_was` | `{"entity_id", "name", "state", "at": timestamp \| null, "before_period"?: true, "spoken"?: {"at"}}`, or `states`, below | history |
| `how_long_on` | `{"entity_id", "name", "state", "seconds", "spoken"?: {"seconds"}}`, or `states`, below | history |
| `min_max_avg` | `{"entity_id", "name", "min", "max", "mean": number \| null, "unit"?, "spoken"?: {"min", "max", "mean"}}`; all three are `null` when the recorder holds no numbers for the entity | statistics |
| `summary` | `{"domain", "counts": {state: integer}}` | the mirror |

`spoken` holds the words of the fields it names ("Spoken forms", section 3): a state that is a reading in a
unit, a moment, a day or a time of day; a moment; a duration; a figure in its unit. `summary` has none.

**Caps.**

- One answer lists at most 8 entities. `total` says how many there are that the key may read; every kind but
  `summary` has it.
- For `state` and `last_changed`, a `state` narrows a description to the entities that are in it now, so
  `domain: light, state: on` answers which lights are on. None of them is an answer: `ok`, with no rows and
  `total: 0`. An entity named by its id is answered whatever state it is in.
- An answer of these two kinds that has to be cut lists what is `on` first, then the rest by entity id. The
  kinds that ask the recorder keep the first 8 by entity id.
- `summary` counts everything the key may read, and is never cut. A group is left out where a member of its own
  domain is counted, so three lamps in one group are three. Every reading counts under `"a number"`, every date
  or time under `"a time"`, and any other state under its own text.
- A recorder read returns at most 500 rows (the newest).
- `detail.truncated: true` says when either cut something. A client then narrows by domain or names ids.

`detail.untrusted: true` marks an answer of `state`, `last_changed` or `summary` in which a state is words, as
in `find`. The other kinds answer figures and the state that was asked for.

**Targets.**

- No target at all (no `entity_ids`, `area` or `domain`) means the caller's own room, taken from its key. A
  caller without an area gets `miss / no_match`.
- A `domain` with no `area` is looked for in the caller's own room too, and only there.
- `area: "*"` asks about everything the key may read.
- Written-out `entity_ids` win over `area` and `domain`.

**When something began.** `when_was` answers when the entity most recently ENTERED the state, `last_changed` when
it entered the one it is in.

- Coming back from `unavailable` or `unknown` in the state it left (a radio dropout, a reload) is not an entry.
- An entity that was in the state when the period began, and entered it at no moment the history has, is
  answered `null` with `"before_period": true`: ask again with a longer `period_hours`.
- A change that the recorder has not written yet is taken from the mirror, and so is `last_changed` where the
  recorder cannot be read.

**A thing with no state `on`.** `when_was` and `how_long_on` ask about `on` when no `state` is given.

- An entity that was never `on` in the period, and was something else than `off` (a thermostat in `heat`, a
  player `playing`), is answered with no figure and no words. Its row is `{"entity_id", "name", "state": "on",
  "states": [string]}`: at most 8 states it was in, by name. Ask again with one of them as `state`.
- A reading and a state of several words are not listed.
- An entity that was only ever `off` is answered 0 seconds, and no moment.

Reasons: as `find`, plus `history_unavailable`.

#### `weather` — scope `house:read`. Listed only when policy.yaml names a weather entity (section 8)

```json
{"type": "object", "required": ["when"], "additionalProperties": false,
 "properties": {"when": {"enum": ["now", "today", "tomorrow", "week"],
                         "description": "now: the current weather only; today: hour by hour for the rest of the day; tomorrow: that day; week: today and the following days, day by day: the one to ask for a weekend or any day after tomorrow. One call is enough"}}}
```

The weather is Home Assistant's own weather entity: the ONE that policy.yaml names. The caller picks `when`
and nothing else.

- The server makes no call of its own to any weather service.
- Where the house is, the server knows only from Home Assistant's own configuration, and only when
  policy.yaml asks it to (`location`, below). This tool needs none of it.
- The current weather is read from the mirror.
- A forecast is read with Home Assistant's response-only service `weather.get_forecasts`, bounded at 10
  seconds: `hourly` for `today`, `daily` for `tomorrow` and `week`, none at all for `now`.
- That service is a READ. It is not one of the nineteen pairs of the frozen service table, and it never
  passes the executor. The facade that sends it takes no domain, service or entity from anybody.
- There is no `say`: the client's language model words the answer.

`detail`:

```json
{"when": "tomorrow",
 "now": {"condition": "cloudy", "temperature": 8.4, "humidity": 81, "wind_speed": 14.2,
         "spoken": {"temperature": "eight and a half degrees", "humidity": "eighty-one per cent",
                    "wind_speed": "fourteen kilometres an hour"}},
 "units": {"temperature": "°C", "wind_speed": "km/h", "precipitation": "mm"},
 "forecast": [{"time": "2026-03-04T12:00:00+00:00", "condition": "rainy", "high": 9.3, "low": 3.1,
               "precipitation": 1.4, "precipitation_probability": 60, "wind_speed": 18.0,
               "spoken": {"time": "tomorrow", "high": "nine and a half degrees", "low": "three degrees",
                          "precipitation": "one point four millimetres",
                          "precipitation_probability": "sixty per cent",
                          "wind_speed": "eighteen kilometres an hour"}}]}
```

**`spoken`** ("Spoken forms", section 3):

- It says each number in the entity's unit for it (a share in per cent). It says nothing for a unit the
  entity does not report.
- An hourly entry's `time` is said as a moment ("today at three o'clock in the afternoon"), a daily one's as
  its day.
- All of it is in `weather.timezone`.
- The server words it from the typed fields alone, so it carries no word of the provider's.

**The forecast.**

- `forecast` is absent for `now`.
- An hourly entry (`today`) has `temperature` where a daily one has `high` and `low`.
- `time` is UTC. The days are whole days of `weather.timezone` (section 8).
- `today` is what is left of that day: at most 24 hourly entries.
- `tomorrow` is its one daily entry.
- `week` is at most 7 daily entries, from today on.

**What the provider sent is UNTRUSTED**, so only typed fields leave the server:

- `condition` is one of Home Assistant's fifteen words (`clear-night`, `cloudy`, `fog`, `hail`, `lightning`,
  `lightning-rainy`, `partlycloudy`, `pouring`, `rainy`, `snowy`, `snowy-rainy`, `sunny`, `windy`,
  `windy-variant`, `exceptional`). Anything else is `unknown`.
- A number is finite and inside a fixed range: temperatures -150..150, humidity and probability 0..100, wind
  speed 0..500, precipitation 0..2000. It is rounded to one decimal (humidity and probability to a whole
  number). A number that is not so is left out.
- A unit is one of `°C` `°F`, `km/h` `mph` `m/s` `kn` `ft/s`, `mm` `in`, or it is left out.
- `time` is written by the server from a time it could parse. An entry without one is dropped.
- No text of the provider (an attribution, an alert, a name) is ever passed on. That is why this read does
  not taint the session.
- Nothing is cached.

**Reasons:** `scope_missing`, `client_suspended`, `rate_limited` (the `read_per_minute` bucket, as `query`),
`invalid_arguments`, `house_not_synced`, and `unavailable / history_unavailable` ("I can't look that up right
now."). The last is answered when the weather cannot be read now:

- the reference resolves to no entity or to several;
- the entity is `unavailable` or `unknown`;
- the forecast call failed, timed out or answered something that is not a forecast.

**Audit.** The `tool_call` audit record carries `when` under `text`. No weather data is written to the audit
trail or to any log line.

#### `location` — scope `house:read`. Listed only when policy.yaml has a `location` key (section 8)

```json
{"type": "object", "additionalProperties": false, "properties": {}}
```

`location` says where the house is, as Home Assistant's own core configuration has it. That is the location
the owner set for the home in Home Assistant, which its Home zone and its weather integrations use.

- The caller sends no argument, so there is nothing to aim.
- Each call is ONE read of that configuration, the WebSocket command `get_config`, bounded at 5 seconds.
- That read is not a service call and not one of the nineteen pairs of the frozen service table. It never
  comes near the executor.
- Nothing is cached. A location the owner moves in Home Assistant is the next answer.
- Of the configuration, only the location is decoded. Its directories, URLs, unit system and list of
  components are dropped where the reply is read.
- There is no `say`: the client's language model words the answer.

`detail`:

```json
{"place": "Elmford, Westshire", "location_name": "Elm Cottage", "latitude": 49.99,
 "longitude": -12.35, "country": "GB", "time_zone": "Europe/London"}
```

| Field | Rule |
|---|---|
| `place` | policy.yaml's `location.place`, the owner's own words, as written; absent when there are none |
| `location_name` | the name Home Assistant gives the home, as one printable line cut to 100 characters; absent when it is empty or the default `Home` (in any case) |
| `latitude`, `longitude` | degrees, rounded to policy.yaml's `location.decimals` places (2 by default: about a kilometre) BEFORE they leave the server. The precise coordinates are never sent, logged or audited |
| `country` | the ISO 3166-1 alpha-2 code Home Assistant holds: a code of two capital letters; absent when unset or not of that shape |
| `time_zone` | the IANA name Home Assistant holds: a name with no space in it; absent when unset or not of that shape |

**Taint.** It is the owner's data, not a third party's. So this read does not taint the session. Being a read,
it is never refused for taint.

**Reasons:** `scope_missing`, `client_suspended`, `rate_limited` (the `read_per_minute` bucket, as `query`),
`invalid_arguments` (any argument at all), and `unavailable / house_unavailable` ("The house isn't answering
right now."). The last is answered when Home Assistant:

- cannot be reached;
- does not answer within 5 seconds;
- refuses;
- or answers a configuration without a latitude and a longitude of the Earth.

**Audit.** The `tool_call` audit record holds no `text`. No part of the location is written to the audit
trail or to any log line.

#### `node_hello` — scope `node:self`, harness-only. Also the 30-second liveness heartbeat.

A node's harness says hello to tell the server which contract versions it speaks, and to learn its outbox URI.
A successful hello, like a successful outbox read, writes NO audit record: a heartbeat every 30 seconds would
bury everything else. A hello refused `invalid_arguments` or `contract_unsupported` is an audit record each
time. Refusals of admission are coalesced into one record a minute, with a `count` (section 9).

```json
{"type": "object", "required": ["manifest"], "additionalProperties": false,
 "properties": {"manifest": {"type": "object", "additionalProperties": false,
   "required": ["name", "version", "contract_min", "contract_max"],
   "properties": {"name": {"type": "string", "maxLength": 64}, "version": {"type": "string", "maxLength": 64},
                  "contract_min": {"type": "integer", "minimum": 1, "maximum": 1000000},
                  "contract_max": {"type": "integer", "minimum": 1, "maximum": 1000000}}}}}
```

`detail`: `{"contract_min": 1, "contract_max": 1, "outbox_uri": "house://outbox/<token>", "policy_serial": 7,
"client_id": "kitchen-node"}`.

- All five fields are always present on `ok`, which carries no `say`.
- `client_id` is the client whose key the call carried, as clients.yaml names it. A node that acts for a
  person should compare it with the id it was set up as, and act for nobody when they differ. Two keys pasted
  the wrong way round are otherwise noticed by nobody: every request is carried out, in the other's name. A
  server of before this field answers without it, and that says nothing either way.
- A node must ignore fields it does not know.
- Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `contract_unsupported`.

**The manifest.**

- `manifest.name` is the name of the node SOFTWARE (for example `"voice-node"`), for logs. It is NOT the
  node's id: the server knows the node from its key.
- `name` and `version` must match `^[A-Za-z0-9._+-]{1,64}$`.
- `0 < contract_min <= contract_max`.
- Any other key (`node_id`, `contract`) is `invalid_arguments`.
- There is no `idempotency_key` and no turn claim (section 2).

**Versions.** The server accepts a hello whose range overlaps the range it serves, today
`contract_min <= 1 <= contract_max`. Otherwise it answers `refused / contract_unsupported`. That answer
carries the usual `say` (a harness tool: never spoken) and NO `detail`.

**When to say hello.**

- Once after every (re)connect, and then every 30 seconds.
- Take `outbox_uri` from EVERY successful answer (section 4).
- A refused hello leaves audit records (above). So a node that was refused should slow down: every 300 seconds
  is plenty.

#### `outbox_ack` — scope `node:self`, harness-only

```json
{"type": "object", "required": ["id", "result"], "additionalProperties": false,
 "properties": {"id": {"type": "string"}, "result": {"enum": ["spoken", "skipped", "failed"]},
                "answer": {"type": "string", "maxLength": 300}}}
```

A node acknowledges each outbox item it has handled (section 4).

- `result` says what the node did:
  - `spoken`, also when a person cut it short;
  - `skipped`: the node chose not to speak it (do-not-disturb, or its time ran out);
  - `failed`: the node could not speak it.
- `answer` is reserved for the deferred `ask` hook. v0.1 accepts it and discards it. It is something a person
  said, so it is written nowhere.
- ANY accepted acknowledgement removes the item for good. Nothing is redelivered after it.
- The answer is `ok` with no `say` and no `detail`.
- `refused / outbox_item_unknown` (already acknowledged, expired, or not this node's) is FINAL. A node does
  not retry it.
- There is no `idempotency_key` and no turn claim.

Reasons: `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `outbox_item_unknown`,
`house_unavailable` (the store could not be written).

### 3.2 Mount `/operator/mcp` — scope `operator:read` (and `operator:transcripts`), read-only

The operator mount is for diagnostics: a laptop or a coding assistant that looks after the house. It is
read-only. It is a separate server object with a disjoint tool registry. A voice key presented here is
answered 403.

**What every result goes through.**

- An attribute ALLOW-list (`domain/queries.py`).
- Token-bearing fields are redacted.
- `"untrusted": true` is set whenever a result contains text a third party wrote: logbook and system-log
  messages, and the attributes `media_title` and `source`.
- `untrusted: true` is ALWAYS set on `history`, `logbook`, `system_log` and `audit_tail`. It is set on
  `entity_get` when the state is not a plain number, or the attributes include `media_title` or `source`.

**No week of who was home.** A stolen or manipulated operator key must not be a week of who was home.

- Operators see the registry entry of every entity.
- The HISTORY and LOGBOOK of `person`, `device_tracker`, `zone` and `alarm_control_panel` entities are not
  served (`invalid_arguments`). A zone's state counts the people in it, and an alarm panel's `armed_away` says
  nobody was.
- Neither are those of every entity of the `mobile_app` and `bermuda` platforms, which follow phones, nor of
  anything labelled `haso_private`.
- `entity_get` leaves the state of all of these out.
- A `logbook` message that says a person, a zone, a tracker, a labelled sensor or a thing the mirror does not
  know triggered an automation says "triggered" alone.
- Any other sensor that says where people are, or what they said, is served until it wears the label
  `haso_private` (`examples/home-assistant/labels.md`).

**Shared answers.**

- All tools share the reasons `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`,
  `house_unavailable`, `house_not_synced`, `history_unavailable`, `no_match`.
- `history` and `logbook` answer `no_match` for an id the mirror does not know, and `house_not_synced` while
  the mirror is unsynced.
- An empty listing is `ok` with `rows: []`.
- `registry_list` serves clients while the house is unsynced.
- An audit trail that cannot be read is `unavailable / history_unavailable`.

**What people said is not diagnostics.** The `text` of an audit record is what somebody SAID to the house,
dictated into `notes_append`, or searched their notes for.

- `operator:read` opens every tool of this mount, and never that.
- `audit_tail` then serves each such record WITHOUT `text`. It carries its `text_digest` instead (so that
  records can still be joined) and `"text_withheld": true`.
- A key that ALSO holds `operator:transcripts` gets `text` as well. It is masked for token-shaped content and
  cut to 500 characters.
- `audit_tail` masks `text` and `session_id`, and nothing else.
- The second scope opens no tool by itself.
- `audit_tail` is the only tool that serves audit records. No other tool repeats a recorded sentence.
  `policy_explain` answers the sentence the operator itself wrote, and does not echo it.

**What the digest still gives away.** It is an unsalted SHA-256. So a short or guessable sentence can be
confirmed by guessing: a one-word notes search, say, or a command made of the names `registry_list` shows.
Withholding protects what cannot be guessed (section 9).

Give the second scope to a key for the investigation that needs the words, and take it away again.
clients.yaml reloads within seconds. A laptop or a coding assistant that looks after the house does not need
it.

| Tool | Input | `detail` |
|---|---|---|
| `registry_list` | `{"kind": "entities" \| "areas" \| "clients", "area"?, "domain"?, "limit"?: 1..200 (50)}` | `{"rows": [...], "total", "truncated"}`. A client row has id, kind, scopes, area, suspended, and `confirm` and `routines` (a sorted list, empty for `none`) when its entry sets them (section 7). It never has key material. |
| `entity_get` | `{"entity_id"}` | `{"entity": {"entity_id", "name", "platform", "unique_id", "area", "labels", "device_class"}, "state": {"state", "last_changed", "attributes": allow-listed}}` |
| `history` | `{"entity_ids": 1..8, "period_hours"?: 1..168 (24)}` | `{"rows": [{"entity_id", "state", "at"}], "truncated"}`; at most 2000 rows, the newest |
| `logbook` | as `history` | `{"rows": [{"at", "name", "message", "entity_id"?}], "truncated", "untrusted": true}` |
| `system_log` | `{"limit"?: 1..200 (50)}` | `{"rows": [{"at", "level", "source", "message", "count"}], "truncated", "untrusted": true}`. Home Assistant serves its system log to ADMINISTRATORS only: in `standalone` mode with a non-admin token this tool answers `unavailable / history_unavailable` |
| `audit_tail` | `{"limit"?: 1..200 (50)}` | `{"rows": [audit record], "untrusted": true}` (section 9). Without the scope `operator:transcripts` a record that holds a `text` comes without it, as `{..., "text_digest", "text_withheld": true}`; with it, `text` is served masked. `session_id` is masked either way |
| `policy_explain` | `{"client": str, "utterance"?: str, "language"?: str, "action"?: {"action", "targets", "value"?, "unit"?, "light"?}}`, exactly one of `utterance` and `action` | `{"outcome", "tier", "reason", "confirmation", "services": [str], "verdicts": [{"entity_id", "tier", "rule", "rule_id"?, "clamp_id"?}], "adjustment"?: {"clamp_id", "requested", "applied"}, "left_out"?: {entity_id: [part]}, "policy_serial"}`. See below the table |

**More on `policy_explain`.** It evaluates only, and adds the reason `unknown_client`.

- `left_out` is as `act` names it (section 3.1).
- It shows the TRUE reason, `out_of_scope` included.
- `admission` is null, `client_suspended` or `scope_missing`: the refusal the named client would meet at the
  call guard. Rate limits are not modelled.
- For an utterance it also gives `intent`.
- An utterance that names a routine whole gives `routine` instead. It is explained as that routine's
  `run_routine` call (section 3.1), with `for_minutes` when a length of time was said. A key-alone routine with its own question (`ask`) is then
  `needs_confirmation`, with `confirmation: "soft"`, although the explanation assumes a wake word: it asks
  on every run. So is whatever the client's `confirm` covers (section 7).
- An utterance that names a routine outside the client's own list (section 7) is explained as what it is for
  that client: a sentence like any other. `routine_left_out` then names the routine, whatever the answer is.
- An utterance that names an agent scene the client may see gives `scene` (its name). It is explained as that
  scene's run, as the fast path plans it.
- Only the running server's operator mount knows the scenes. The command `haso-mcp policy-explain` reads no
  scenes file.
- Only the running server's operator mount knows the volumes an `unmute` sets back (`act`, section 3.1). The
  command `haso-mcp policy-explain` knows none, so it gives a player that cannot mute, in an `unmute`, the
  rule `volume_unknown`.
- A sentence that misses is `miss / not_recognised`, `not_actionable` or `no_match`, with
  `detail: {"fast_path", "admission"}`. An `action` that resolves to nothing is `miss / no_match`, with
  `detail: {"resolution", "admission"}`.
- A blank or over-long utterance is `invalid_arguments`.

**`rule`** in a verdict of `policy_explain` says which rule placed that entity (`VerdictRule` in
`domain/decisions.py`). It is one of:

| Group | Values |
|---|---|
| within the key's own reach | `key_alone_area`, `key_alone_shared`, `key_alone_routine` |
| it needs the button | `witness_scope`, `witness_service`, `witness_label`, `no_clamp` (a number, a light's colour temperature included, that no clamp bounds), `witness_color` (a colour that policy.yaml does not open to the key alone) |
| it refuses the whole request | `out_of_scope`, `unaudited_scene`, `scene_changed`, `undeclared_script`, `never_rule`, `not_in_service_table` |
| it is sent nothing, and the others go ahead | `volume_unknown` (an `unmute` of a player that cannot mute, of which the server remembers no volume; with no other target left, the request is `refused / volume_unknown`) |

`haso-mcp reach` prints the first three. What an owner changes for each, and which no file changes:
`docs/MAINTAINING.md` section 3.

### 3.3 Mount `/household/mcp` — scopes `household:read`, `household:write`

The household mount gives a voice client's language model the household's calendar, notes and to-do lists,
a way to put a short note on the phone of a person household.yaml lists, and a way to have the house say a
sentence in another room. Read it before you switch the mount on: everything it returns is untrusted text.

- It is served ONLY when `household_file` is set. Even then, only the tools whose source household.yaml
  configures are served (section 12).
- It is a THIRD separate server object, with its own tool registry.
- It takes `voice` keys. An operator key is answered 403.
- A voice key without the household scopes sees an empty tool list. It gets the same JSON-RPC "Unknown tool"
  as on the other mounts. That is also what `act` gets here, and what `agenda` gets on `/voice/mcp`.
- Calls carry the turn claims of section 2.

**Everything this mount returns is untrusted, on every read.**

- The `detail` of every read answered `ok` carries `"untrusted": true`. Other details hold only the owner's
  own words or counts, and no such mark.
- Calendar titles, notes, stored mail and the items of a shared list are text a third party may have written,
  WHOEVER wrote it and WHENEVER.
- There is no trusted namespace.
- Nothing of it is ever put into `say`.

**A read ends house control for the session, unless household.yaml says otherwise.** A tainted session refuses
the tools that act (`act`, `run_routine`, `undo`, `run_scene`, `save_scene`), the five household writes, and
any sentence without a wake word. A sentence that followed the wake word is still carried out through
`handle_utterance`, unless it names a routine.

- Every `agenda`, `notes_search`, `notes_read` and `todo_list` answered `ok` marks the caller's session
  tainted in the SERVER's mirror (cause `household_read`). That holds whatever the client claims afterwards.
- So a following `act`, `run_routine` or `undo` of that session is `refused / tainted_session`. So is a
  `handle_utterance` without a wake word, or one that names a routine (section 3.1).
- Taint is marked when a note is READ, not when it was written. Mail stored yesterday taints the fresh
  session that reads it today.
- The five writes (`notes_append`, `todo_add`, `todo_done`, `send_to_phone`, `say_in_room`) are refused with
  `tainted_session` once the session is tainted. A turn without a usable claim counts as tainted. So a
  poisoned note or item cannot have itself copied, an item ticked, itself sent to somebody's phone, or itself
  said aloud in another room.
- A READ without a usable claim names no session the server could mark. So it is `refused / tainted_session`
  too, and nothing is read. Otherwise the text would reach a model whose next `act` the server could not tell
  from a clean one.

**`reads_taint: false`.** With `reads_taint: false` in household.yaml (section 12), the owner switches the
first rule off, and only the first.

- A household read then marks nothing. House control and the five writes go on after it in that session.
- So what the household's calendar, notes, mail and lists say can steer a model that goes on to act.
- A session tainted by anything ELSE is refused exactly as before: by the client's own claim (a web page it
  read), an unusable claim, an announcement (section 4), or a mirror that had to forget.
- Every read answered `ok` still says `"untrusted": true`.

**A client with `confirm: always` is asked before each of the five writes** (`clients[].confirm`, section 7).
No other client is asked anything on this mount.

- It is a SOFT round of section 5, with a state sealed for this mount alone. The person says yes, and the
  identical call writes once.
- The question says what was dictated, when it is a phrase of the vocabulary (section 4), and else "that".
  Nothing that means something goes missing in between: a number keeps its marks ("1.5 kg flour", "2% milk",
  "at 8:30", "£20") and a list its commas. Only brackets, quotes and the ends of sentences go. Text that would
  lose anything else ("180 °C") is "that":

| Tool | The question |
|---|---|
| `notes_append` | "Shall I note down feed the cat?", "Shall I note that down?" |
| `todo_add` | "Shall I add oat milk to the shopping list?" Of several things it names every one, or says how many they are: "Shall I add 12 things to the shopping list?" |
| `todo_done` | "Shall I tick off bread and eggs on the shopping list?", in the same way. One of several that is not on the list is named as well: it may be there when the yes comes |
| `send_to_phone` | "Shall I send the note back by six to Ana's phone?", with a destination ", with directions to Old Mill?" A title is said too: "Shall I send the note back by six, titled Ana is hurt, to Ben's phone?", or ", with a title of its own," when it cannot be said. How to travel is not said |
| `say_in_room` | "Shall I say dinner is ready in the Snug?" |

- Nobody is asked about a write that could not be done: a list, a person, a room or an open item there is
  not, a note too long for a phone or with a web address in it, or a line that `speech.never_say` rules out,
  is answered at once, as below. So is a tainted session, and so is anything but `notes_append` while Home
  Assistant is away, or when it no longer has that list or script.
- The yes is bound to the client, the tool and the digest of ALL the arguments. A session tainted before the
  yes comes is refused, and nothing is written.
- The same yes sent again is `refused / challenge_unknown` and writes nothing, as every used-up confirmation.
  For 60 seconds its `say` is what the first was answered: "Added.", or "I couldn't save that right now."
  While the first is being written it is "I'm still working on that." (section 1). A write whose caller hung
  up in the middle may have been done or not, and is told as "I tried, but it didn't respond."
- The question itself is on no log line and not on the trail. A `challenge` record says that it was asked and
  answered (section 9).

**The descriptions say which rule holds.** The descriptions of all the tools but `notes_read` say so. A model
then neither refuses what the server would do, nor promises what it would refuse.

- With the default, `agenda`, `notes_search` and `todo_list` say that reading "ends house control for this
  conversation", and the five writes that they are refused once the conversation has read untrusted content.
- Without it, they say that it does not. They also say that a write is still refused once the conversation
  has taken in untrusted content from elsewhere, such as a web page or an announcement, or when the house
  cannot tell whether it has (an unusable claim, a mirror that had to forget).

| Tool | Scope, bucket | Input | `detail` |
|---|---|---|---|
| `agenda` | `household:read`, the `read_per_minute` bucket | `{"range": "today" \| "tomorrow" \| "week"}`, whole days of `calendar.timezone` | `{"untrusted": true, "range", "events": [{"start", "end", "all_day", "summary", "spoken"?: {"start", "end"?}}], "truncated"?: true, "unread_calendars"?: integer}`. `spoken` says when the event starts and ends, in `calendar.timezone` ("Spoken forms", section 3). Of an all-day event, whose `end` is the day AFTER its last, it says the first day, and as `end` the last day when that is another; the server words it from the times it parsed, never from the event's text. At most 20 events, oldest first by the moment they start, of the LISTED calendars only: `truncated` when there were more (the latest are left out), `unread_calendars` the number of listed calendars whose reference no longer resolves (both absent otherwise). `summary` is one printable line (control and invisible characters are dropped) cut to 120 characters. Description, location, attendees, links and organiser are dropped where the reply is decoded. There are no calendar writes |
| `notes_search` | `household:read`, `read_per_minute` | `{"query": 1..80 characters, "limit"?: 1..5 (5)}`. A SUBSTRING, never a pattern. Neither case counts, nor how an accent is stored (both sides are read as NFKC), nor a curly apostrophe for a straight one | `{"untrusted": true, "notes": [{"note_id", "title", "source", "line"?}]}`; nothing found is `miss / no_match`. `line` is the line that holds the words, wherever in the note it stands (the first such line, and in `voice-inbox.md` the newest), one printable line cut to 520 characters; absent when the words span lines. Scans at most 2,000 files and 20 MB: the folder's own notes in name order, then `mail/` newest first. `"truncated": true` in `detail` when a cap cut the scan, or a file or a folder could not be read, on a miss too (the key is absent otherwise); when NOT ONE note could be read the answer is `unavailable / history_unavailable`. `"more": true` when more notes hold the words than `limit` lets it list: search again with more exact words (absent otherwise) |
| `notes_read` | `household:read`, `read_per_minute` | `{"note_id": 1..200 characters}`, an opaque id a search answered | `{"untrusted": true, "note_id", "source": "voice" \| "email" \| "file", "body", "truncated"}`; the body is cut to 2,000 characters: the note's beginning, but of `voice-inbox.md`, which only ever grows, the newest whole lines that fit. ANY id that does not resolve to a regular `.md` file inside the notes directory (`..`, an absolute path, a symlink out, a hidden file, another suffix) is `miss / no_match`, exactly like a note that does not exist. The file is then opened from the directory down with no symlink followed at any step. So a file or folder swapped for a symlink AFTER that check is `unavailable / history_unavailable`, never another file's text |
| `notes_append` | `household:write`, the `household_write_per_minute` bucket | `{"text": 1..500 characters, not blank}` | none; `say` is "Noted.". An append that ran out of time (5 s) may still land. Appends `- <date> <time> <text>` to the ONE file `voice-inbox.md`, in the household's zone: `calendar.timezone` where household.yaml writes one, else the zone policy.yaml says times in ("Spoken forms", section 3). With neither, the time is in UTC and is followed by ` UTC`. Control characters and line breaks are removed. The client never names a file |
| `todo_list` | `household:read`, `read_per_minute` | `{"list"?: 1..32 characters}`: the OWNER's name for one of the lists household.yaml names (section 12), ignoring case and outer spaces; absent means `todo.default`. Never an entity id: there is no field for one | `{"untrusted": true, "list": name, "items": [summary]}`: the OPEN items in the list's own order, summaries only (description, due date and uid are dropped where the reply is decoded), each one printable line cut to 200 characters, at most 50. `"truncated": true` when the list holds more (the key is absent otherwise). An empty list is `ok` with `items: []` |
| `todo_add` | `household:write`, `household_write_per_minute` | `{"item": 1..200 characters, "also"?: at most 19 strings of 1..200 characters, "list"?}`. `item` and each entry of `also` is reduced to ONE printable line (white space runs become a space, control and invisible characters go); nothing left is `invalid_arguments` | none; `say` is "Added.", or "Added 6 things.". `also` holds what else was named in the same breath: one call and one write of the bucket, sent to Home Assistant one item after the other. A thing named twice is added once. The first that fails ends the call: `unavailable` when nothing was added for certain, else `partial / some_calls_failed` ("Several items in one call", below) |
| `todo_done` | `household:write`, `household_write_per_minute` | as `todo_add` | none; `say` is "Ticked off.", or "Ticked off 5 things.". Marks completed, for `item` and for each entry of `also`, the ONE open item whose summary equals it, ignoring case, white space at either end, how an accent is stored (NFKC) and a curly apostrophe for a straight one. The list is read once. When one thing was asked for, no such item is `miss / no_match`, "I can't find that on the list.", `{"matches": 0}`; several are `miss / no_match`, "More than one item matches that, so I've left them.", `{"matches": n}`; both change nothing. Of several, those with one match are ticked off and the others are named ("Several items in one call", below). Nothing that was read is answered, so it does not taint. No delete, no rename, no due dates |
| `send_to_phone` | `household:write`, `household_write_per_minute` | `{"person": 1..40 characters, "text": 1..400 characters, "title"?: 1..60 characters, "destination"?: 1..200 characters, "mode"?: "driving" \| "walking" \| "transit" \| "cycling"}`. Each text is reduced to ONE printable line, as `todo_add`'s item is; nothing left is `invalid_arguments`. `person` must then be one of the names household.yaml's `phones` lists (section 12), whole, ignoring case; the tool's description names them. A `text` whose first word holds an underscore, or is `TTS` in any case, is `invalid_arguments`: the Companion app would take it as a command. A `text`, `title` or `destination` that holds `{{`, `{%` or `{#` is `invalid_arguments` too: a Home Assistant before 2024.10 renders a notify action's message and title as a template, which can read any entity's state. One that holds a web address is `invalid_arguments` as well, below. `mode` goes with a `destination` only; alone it is `invalid_arguments` | none; `say` is "Sent to Alice's phone.", in household.yaml's spelling of the name. Sent means Home Assistant took the push, never that the phone showed it; a send that was never answered may still arrive, and is `partial / some_calls_failed`, "I'm not sure that it was sent to Alice's phone." ONE note per call, to ONE person, and nothing is read, so it does not taint |
| `say_in_room` | `household:write`, `household_write_per_minute` | `{"room": 1..40 characters, "text": 1..200 characters}`, both required. `room` is one of the rooms household.yaml's `speech` names (section 12), matched whole, ignoring case and white space at either end. `text` is ONE line: a control character, a line break or an invisible character (zero-width, a direction override) is `invalid_arguments`, never cleaned away; a run of spaces becomes one space, and spaces at either end go | none; `say` is "Said it in the Kitchen.", the room as household.yaml spells it. Starts the owner's ONE speech script and does not wait for it, so `ok` means the house was ASKED, never that anybody heard. An unknown room is `refused / invalid_arguments`, "I can only speak in the Kitchen or the Snug." (every configured name, as spelled there), `{"rooms": [the configured names]}`. A call that was never answered may still have been said, and is `partial / some_calls_failed`, "I'm not sure that it was said in the Kitchen." Nothing is read, so it does not taint |

**Several items in one call.** `todo_add` and `todo_done` take up to twenty things, `item` and `also`. When not
all of them were done, `detail` and `say` tell them apart, in the caller's own words. A key is absent when it
would be empty:

| `detail` | `say` | What became of them |
|---|---|---|
| `added` or `ticked_off`: integer | "I added 2 of 4 things." | done; a thing named twice in one call counts once |
| `unknown`: [the one item] | "I'm not sure that tea was added." | it was sent and never answered, so it may stand on the list: do not send it again unasked |
| `not_added` or `not_ticked_off` | "I couldn't add eggs." | Home Assistant refused it, or it was never sent |
| `not_found` (`todo_done`) | "I can't find jam on the list." | no open item has that name |
| `several_match` (`todo_done`) | "More than one item matches milk." | which one is meant is not clear, so none was ticked off |

- The status is `partial / some_calls_failed` when anything was done or may have been, also for the only item
  of a call (`added: 0`, `unknown: [item]`), and `miss / no_match` when `todo_done` found not one to tick off.
- `say` names the items while their names take at most 200 characters together, and otherwise says how many
  they are ("I couldn't add 9 of them."). `detail` always has them all.
- **Time.** A call about several items goes on for six seconds at most: no item is begun that would not end in
  them at the pace of the slowest so far, and one that is late is `unknown`. A client's own limit should be
  longer, eight seconds say. The FIRST item, like the only one of a call, has ten seconds whatever the others.

**A list's name.** The descriptions of the three to-do tools name the configured lists, the default one first
(`Lists: "shopping"; "jobs". The first is meant when none is named.`). A `list` is also matched without a
leading "the" and a trailing "list", as a person says it, on either side: "the shopping list" is the list called
`shopping`, and "shopping" the one called `shopping list`. A list that has those very words for its name comes
first, and words that could mean two lists mean neither.

**An unknown list.** A `list` that is not one of the configured names is `miss / no_match`, "I don't know a
list called that.", with `detail: {"lists": [the configured names]}`: the owner's words, not third-party
text. Nothing is asked of Home Assistant.

**An unknown person.** A `person` that is not one of the configured names is `miss / no_match`, "I don't
have a phone for anyone called that.", with `detail: {"people": [the configured names]}`: the owner's words,
in the order of household.yaml. Nothing is asked of Home Assistant.

**A web address in a note.** `refused / invalid_arguments`, "I can't put a web address on a phone.", when
`text`, `title` or `destination` (it stands in for a title that is not given) holds one. The only link of a note
is the server's own. What counts, after full-width characters are read as plain ones and characters that are
not drawn at all, and the marks on letters, are left out:

- a scheme and `://`, and `www.`;
- a full stop with a character that is no space right before it and two letters, or `xn--`, right behind it:
  `x.example/p`, and the end of an e-mail address;
- the same behind an ideographic full stop, unless the letters behind it are Chinese or Japanese;
- four numbers parted by full stops, `192.0.2.7`.

"20:15", "3.50", "8.30pm", "e.g. milk" and "St. Mary" are none. "Buy milk.Thanks", without the space, is taken
for one: nothing tells it from a domain name.

**A note too long to send.** `refused / invalid_arguments`, "That's too long to send to a phone.", when the
link would be longer than 2,048 characters, or when the push would not stay under 3,500 bytes: the UTF-8 of
the message, of the title and of `data` written as compact JSON. Nothing is sent, and nothing is cut.

**How the to-do tools reach Home Assistant.** They use a facade of their own (`TodoHa`).

- It takes WHICH configured list, the item text and, to complete, an item it read itself.
- It sends `todo.get_items` (with `return_response`, open items only), `todo.add_item`, and
  `todo.update_item` with the one status `completed`.
- These three are NOT among the nineteen pairs of the frozen service table. They never pass the executor, the
  policy engine or a confirmation. What they can touch is a list the owner named, and nothing else.

**How `send_to_phone` reaches a phone.** It uses a facade of its own (`PhoneHa`).

- It takes WHICH person's phone, as the action household.yaml names for it, and a push the server built.
  An action household.yaml does not name is refused before anything is sent, and so is one that is not a
  Companion app phone's own, `mobile_app_<device>`.
- It sends ONE service call: the Companion app's legacy per-phone action `notify.<notify>`, with `message`,
  `title` and `data`, and no target. Not `notify.send_message`: that action drops `data`, and the link with
  it.
- It is NOT among the nineteen pairs of the frozen service table. It never passes the executor, the policy
  engine or a confirmation. What it can reach is a phone the owner named, and nothing else.
- `message` is the `text`. `title` is the `title`; without one, the `destination`; without either, there is
  no title.
- The SERVER writes the link, from `destination` and `mode`. No field takes a URL, `data` or an action. No
  start is ever sent, so the maps app starts from where the phone is.
  - `maps: apple`: `https://maps.apple.com/directions?destination=<destination>`, then `&mode=<mode>` when
    a mode is given;
  - `maps: google`: `https://www.google.com/maps/dir/?api=1&destination=<destination>`, then
    `&travelmode=<mode>`, where `cycling` is written `bicycling`;
  - the destination is percent-encoded as UTF-8: a space is `%20`, a comma `%2C`, an ampersand `%26`, a
    slash `%2F`;
  - the link is refused unless it is `https`, its host is exactly `maps.apple.com` or `www.google.com` (no
    user, no port) with that app's path (`/directions`, `/maps/dir/`), it has no fragment, it is visible
    ASCII only, and it is at most 2,048 characters.
- `data` is `{"group": "haso"}` without a destination. With one it is `{"url": <link>, "clickAction":
  <link>, "group": "haso", "tag": "haso-route-<h>"}`. The link is there twice because the Companion app
  for iOS opens `url` on a tap, and the one for Android opens `clickAction`. `<h>` is the first 12
  hexadecimal digits of the SHA-256 of the destination in lower case, so a second note to the same place
  replaces the first on the phone. Nothing else is ever in `data`: no `push`, `apns_headers`, `actions`,
  `action_data`, `shortcut` or `command`.
- The note LEAVES the house. Home Assistant hands it to its push relay, which hands it to Apple's or
  Google's push service. The relay delivers at most 500 notifications a day to each phone (critical
  alerts aside; the count starts again at midnight UTC), and Home Assistant only logs a push the relay
  refuses. Such a note is still answered as sent.

Alice's phone, `maps: apple`, for `{"person": "alice", "text": "Dinner is at seven.", "destination":
"Old Mill, Elm Lane", "mode": "walking"}`:

```json
{"type": "call_service", "domain": "notify", "service": "mobile_app_alice_phone",
 "service_data": {
   "message": "Dinner is at seven.",
   "title": "Old Mill, Elm Lane",
   "data": {
     "url": "https://maps.apple.com/directions?destination=Old%20Mill%2C%20Elm%20Lane&mode=walking",
     "clickAction": "https://maps.apple.com/directions?destination=Old%20Mill%2C%20Elm%20Lane&mode=walking",
     "group": "haso",
     "tag": "haso-route-d50bf37d52b6"}}}
```

UNVERIFIED against a real phone, and against a real Home Assistant's notify actions. What is assumed: the
legacy action takes `message`, `title` and `data` as above, and answers `not_found` for an action it does
not have; a tap on the note opens the link, from `url` on iOS and from `clickAction` on Android (an https
link there opens in whichever app handles it); `group` gathers the notes; `tag` replaces an earlier note
with the same tag.

**What a client should do about taint.**

- While household reads taint (household.yaml's `reads_taint`, the default), a client should treat
  `todo_list` as a read of untrusted content. It should refuse `todo_add`, `todo_done`, `send_to_phone` and
  `say_in_room` itself in a conversation that has read any. The server makes both checks again, on its own
  mirror, whatever a client does.
- With `reads_taint: false` the server marks no household read. A client that still counts one as untrusted
  content refuses what the server would do, while the tools' descriptions tell its model that reading ends
  nothing. Configure such a client to match.
- Either way, the server refuses the writes, on its own mirror, in a session tainted otherwise.

UNVERIFIED against a real Home Assistant: above all, the shape of the `todo.get_items` response. It is
assumed to be `{"response": {<entity id>: {"items": [{"summary", "uid", "status"}]}}}`. An envelope of
another shape is `unavailable / house_unavailable`; a row of another shape is skipped.

**Reasons:**

- `scope_missing`, `client_suspended`, `rate_limited`, `invalid_arguments`, `no_match`;
- `some_calls_failed` (`todo_add`, `todo_done`, `send_to_phone`, `say_in_room`: something was done, or may have
  been because no answer came). A household write takes no idempotency key, so a client does not send it again
  unless the person asks;
- `tainted_session` (the five writes; while reads taint, also a read without a usable claim);
- `house_unavailable` and `house_not_synced`:
  - for `agenda`: Home Assistant is down, or NOT ONE listed calendar resolves any more. That is never
    answered as an empty day. So too when ONE listed calendar resolves and cannot be read: half a day is not
    answered as the day. A synced calendar whose last fetch failed is such a one, until it is fetched again,
    which for some integrations is a day later;
  - for the to-do tools: Home Assistant is down or refuses, or is late with a list that is read, or the asked
    list's reference resolves to no one `todo` entity, or to one whose state is `unavailable` (a synced list
    that lost its login), or that has no state yet because Home Assistant is starting. Home Assistant skips such
    a list in silence and reports success, so nothing is sent. That is never answered as an empty list, nor as
    added;
  - for `send_to_phone` (`house_unavailable` only): Home Assistant is down or refuses the push, which is what
    it does with an action it does not know (`ha.request.failed` with `error_code=not_found`: the
    phone was set up again under another name). That is never answered as sent;
  - for `say_in_room`: Home Assistant is down or refuses, or the speech script's reference resolves to no one
    `script` entity, or to one that is `unavailable`, as a script is whose last edit does not validate, or that
    has no state yet because Home Assistant is starting. Then nothing was started. No other script is ever
    started;
  - the notes tools keep working meanwhile;
- `history_unavailable`: the notes directory cannot be read or written, or did not answer within 5 seconds. An
  append may then have been written all the same.

**Audit.** Every call that ends is audited as a TOOL_CALL record; one whose client hung up in the middle is not
(section 9). Its `text` is the query, the note id, the appended words or, for the to-do tools, `<list name>:
<item>`, several items parted by `; ` (`todo_list`: the list's name). That text never reaches a log line. A
`send_to_phone` record has no `text` at all: nothing of the note, its title, its destination or
its link, and neither the person nor the phone's action, is kept in the audit trail or written to a log line,
a span or a metric. `say_in_room`'s record keeps neither the room nor the words: it has no `text` and no
`text_digest` (section 9).

**`say_in_room`: a sentence said in another room.** The house says one line on another room's speaker. One
Home Assistant script that the OWNER writes decides how: which speaker, which voice, how loud (section 12,
`docs/RUNBOOK.md` section 6). The server only starts it, with two variables it checked.

- The description names the rooms household.yaml's `speech.rooms` lists, as `run_routine` names its routines.
  A room outside them is refused with the configured names in `say` and in `detail` (the owner's words, not
  third-party text), and nothing is asked of Home Assistant.
- A sentence is said as it was asked or not at all. An unprintable character is refused, never dropped: what
  is left after dropping one is not what the person asked to be said.
- A line that holds one of household.yaml's `speech.never_say` is refused, from every client, and nothing is
  sent: a speaker that said the wake word would wake the node beside it, and the rest of the line would be a
  command there, in a conversation of its own with no taint. Only letters and digits that somebody can see are
  compared, from the start of a word, whatever stands between them: "HEY-COTTAGE!", "h e y cottage" and "Hey
  cottages" are all `hey cottage`, and "they cottage" is not. Another spelling of the same sound ("hay
  cottage") is not found.
- The ONE request is `script.turn_on` on the script's entity with
  `{"variables": {"room": <the room as household.yaml spells it>, "message": <text>}}`. It returns once the
  script has STARTED. No other variable, no entity id, no service and no script comes from a client.
- It uses a facade of its own, `SpeechHa`, built with the configured script and rooms. It takes a room and
  the text; it refuses a room household.yaml does not name, and it has no parameter that could name another
  script. The script is found by its reference on the mirror.
- `script.turn_on` is one of the nineteen pairs of the frozen table, for routines (section 8). This request
  is another type: it never passes the executor, the policy engine or a confirmation, and policy.yaml does
  not list the script. What the script does with the two variables is the owner's: whatever it does, a key
  with `household:write` can have it done, six times a minute.
- No log field, span attribute or metric label holds the room or the words. `household.speech.started`
  counts the scripts started (`docs/TELEMETRY.md` section 3); the outcome is the TOOL_CALL record's.
- A client should refuse it itself in a conversation that has read untrusted content, as it does `todo_add`.
  The server refuses it again, on its own mirror.

UNVERIFIED against a real Home Assistant and a real speaker: that `script.turn_on` with `variables` answers
once the script has started, without waiting for it to end, and the example script in `docs/RUNBOOK.md`
section 6.

## 4. Resources (`domain/outbox.py`)

Resources are documents a node reads, not tools it calls. This section is for node authors: the context
documents, the vocabulary, and the outbox through which the house speaks.

| URI | Scope | Content |
|---|---|---|
| `house://persona` | `house:read` | text: how the assistant should sound (owner-written) |
| `house://map/self` | `house:read` | text: the caller's area and the entities it may read |
| `house://quirks` | `house:read` | text: owner-written notes on devices that behave oddly |
| `house://vocabulary` | `house:read` | text: names the caller is likely to say, one per line, most likely first |
| `house://outbox/<token>` | `node:self` | JSON `{"items": [item]}`; the URI comes from `node_hello` |

**Rules for every resource.**

- The four context resources are plain text.
- `resources/list` names them, in the order of this table, to a key that may read them, and to no other key.
  No outbox is ever listed.
- No resource read carries a turn claim (section 2).
- Results are private to the caller. They must not be cached across principals (`ttlMs: 0`,
  `cacheScope: "private"`).
- Every resource read passes the same admission as a tool call (kind, scope, suspension, rate limit). It is
  accounted for the same way.

**Every failure looks the same.** EVERY refused read is answered JSON-RPC `-32602` "Unknown resource",
deliberately indistinguishable. That covers scope, suspension, rate limit, and an unknown or a foreign URI.
A read that cannot be SERVED gets the same answer:

- `house://map/self` and `house://vocabulary` while the mirror is not synced: before its first load, and
  while it loads again after a registry change;
- an outbox whose queue does not answer in time.

Each of these is concluded with its true `unavailable` reason in the audit trail. A node re-reads a context
resource that failed at its next successful hello or reconnect. It also re-reads the vocabulary on a timer
(below).

**The vocabulary** (`house://vocabulary`) is a SPELLING aid for a node's speech to text. It lists the names
a person at that node is likely to say, so that a far, quiet name is written down as the house spells it. It
is never evidence of what was said. It is never given to a node's chat model, its prompt, its history or a
tool call; a transcriber that is itself a language model receives it, quoted, as a spelling aid only.
Supplying it taints nothing.

The names are the house's. Some were written by an integration, or by anybody who may rename a device. The
phrase rule below bounds their shape, never their meaning. So a node quotes them, and frames them as names to
spell (`docs/ARCHITECTURE.md` section 12).

A read is accounted like any context read: `resource_context`, scope `house:read`, the `read_per_minute`
bucket, one `tool_call` audit record, `reads.answered` at debug.

For Elm Cottage's kitchen node, before it has used anything, the answer begins like this (the order is
explained below; "living room" is an alias of the Lounge):

```text
Kitchen
Lounge
living room
Hallway
goodnight
welcome home
restart home assistant
fountain off
Hallway Ceiling
```

**Format.**

- ONE text item, `mimeType: "text/plain"`, UTF-8.
- One phrase per line, separated by `\n`, the MOST LIKELY FIRST.
- No header, comment, numbering or markup, and no line break after the last.
- An empty text is a valid answer: no names.
- A phrase is a NAME a person says: an area, a thing, a routine, a scene. It is never an id, a state, a value,
  a sentence, a command or an instruction.
- A reader also accepts `\r\n` and any Unicode line break, and ignores blank lines.

**The phrase rule.** Every line keeps it, and a reader applies it to every line it is given.

First normalise:

1. Unicode NFKC.
2. `’` (U+2019) read as `'`.
3. Every run of white space, as Python's `str.split()` finds it, made ONE space. That includes a tab, a
   no-break space, U+0085, U+2028 and U+2029.
4. Both ends trimmed.

Then keep the line only if ALL of these hold:

- It is 1 to 48 characters long, has 1 to 6 words (split on the space) and at least one letter
  (`str.isalpha`).
- Every character is one of these: a letter or mark of any script (Unicode categories L and M) other than an
  enclosing mark (Me, such as the keycap U+20E3); a decimal digit (Nd); the space; `'`, `-`, `.` or `&`.
- No character is DEFAULT-IGNORABLE, that is drawn as nothing at all: U+00AD, U+034F, U+061C,
  U+115F-U+1160, U+17B4-U+17B5, U+180B-U+180F, U+200B-U+200F, U+202A-U+202E, U+2060-U+206F, U+3164,
  U+FE00-U+FE0F, U+FEFF, U+FFA0, U+FFF0-U+FFF8, U+1BCA0-U+1BCA3, U+1D173-U+1D17A and U+E0000-U+E0FFF.
  This is Unicode's `Default_Ignorable_Code_Point`, written out because Python's `unicodedata` does not name
  it. Among these are letters (the Hangul fillers) and marks (the variation selectors). They would otherwise
  join words that look apart into one, or hide characters in a word.
- A mark (M) stands only after a letter, a decimal digit or another mark. A mark is drawn on the character
  before it. So first in a word, or after `'`, `-`, `.` or `&`, it is drawn on nothing.

Anything else refuses the line WHOLE: a quote, a colon, a bracket, a slash, `_`, a control, format,
private-use or unassigned character, a symbol, an emoji, a keycap. A reader never repairs or cuts a line.
Repeats compare with `str.casefold()`, and the first spelling, the likelier, is kept.

**Caps.**

- At most 150 phrases and 3,000 characters, counted as the sum of the phrases' lengths. Separators do not
  count.
- The list stops at the first phrase that would break a cap. So the likeliest names are the ones that
  survive the cut.
- A reader stops at the same place.
- A reader refuses WHOLE a text longer than 32,768 characters, and counts it as a failed read.

**From a name to a phrase**, in this order:

1. Unicode NFKC.
2. `’` (U+2019) read as `'`.
3. Every punctuation mark, symbol and format character (Unicode categories P, S and Cf), and every
   default-ignorable one, other than `'`, `-`, `.` and `&`, made a space.
4. White space folded and trimmed, as the phrase rule does it.
5. The phrase rule. A name that still breaks it is left out.

Examples:

- `Lamp (left)` is said `Lamp left`.
- `Tv_Room` is `Tv Room`.
- `Kitchen’s Light` is `Kitchen's Light`.
- `Lamp ⑴`, which NFKC makes `Lamp (1)`, is `Lamp 1`.
- An emoji, and the selector or joiner that comes with it, are spaces too. A sun and its variation selector,
  U+2600 U+FE0F, before `Garden` leave `Garden`.
- So is a zero-width non-joiner inside a word, which splits it in two.
- Eight words joined by Hangul fillers are eight words, and too many.
- A keycap leaves an enclosing mark behind. A name that holds one is left out.

**What is named.** An entity is LISTED when all of these hold:

- the key may read it: inside its key-alone or witness scope, and on no NEVER list (what `find` searches);
- its owner has not hidden it: `hidden_by` is not `user`. One that Home Assistant hid itself, such as a member
  of a light group that hides its members, is named;
- it has no `entity_category` (neither `config` nor `diagnostic`);
- its name is not its own entity id;
- its domain is none that is never named;
- for a scene: policy.yaml audits it (`audited_scenes`, section 8).

Never named:

- `script` (said as a routine);
- `weather` (asked about);
- `calendar` and `todo`: their names may be written outside the house, as a shared calendar's is, and such
  text must never shape a transcript;
- `event`, `notify`, `image`, `tts`, `stt`, `conversation`, `assist_satellite`, `wake_word` and `ai_task`:
  parts of Home Assistant or of a device, which nobody calls by a name.

An entity is ACTABLE when it is listed, the key holds `house:act`, and its domain is one the frozen service
table acts on (section 8; `script` excepted). An area is named only when it holds a listed entity or is the
caller's own. It is named by its name, never by its id.

**The order.** Every name is followed at once by its aliases.

1. The caller's own area, from its KEY, when the house has that area.
2. What THIS caller used: the actable entities and the routines with at least one `execution` record of
   this client among the newest 5,000 records of the audit trail. An `undo` does not count (`undo_of` is set
   on it). Most executions first, ties by name. A routine counts the executions of its script.
   - The 5,000 are the newest records of every kind and of every client, these reads among them. Each read
     leaves a `tool_call` record: some 144 a day for each node. So in a quiet house of several nodes they may
     reach back only a few days.
   - When one of a client's own executions leaves them, its list shows that about 5,000 records were written
     since. That is a weak sign of how much the house recorded, never of what anybody did.
3. Every other area that holds a listed entity: more actable entities first, then by name.
4. The routines there are for the caller (section 7), only for a key that holds `house:act`, in policy.yaml's
   order. Each is SAID as its id, with every run of `_`, `.`, `+` and `-` read as one space (`welcome_home`
   is `welcome home`). Never its
   `about`, its `phrases` (sentences, not names), its script's name or its `say`. Then, for the same key, the
   names of the agent scenes it may see (section 3.1, `run_scene`), in the order they were first saved.
5. The actable entities not named yet, by domain (`light`, `climate`, `cover`, `media_player`, `scene`,
   `vacuum`, `fan`, `switch`, `sensor`, `binary_sensor`, then any other domain alphabetically), by name
   within a domain.
6. Every other listed entity (one the key may read and not act on), in the same order.

**Never in it:**

- a state, an attribute or a number of the house;
- an entity id or an area id;
- anything the key may not read. NO ORACLE: the name of an area outside its reach never appears;
- the household's lists, calendars, notes or mail;
- the `text` or `text_digest` of an audit record, which this read never looks at;
- another client's use. The order never tells one client what another did.

**Fresh at every read.** The list is built from the mirror at each read.

- A rename, an alias, a new area or a hidden flag shows at the first read after the mirror has loaded again.
  Meanwhile the read is refused (above), never served empty.
- The routines and the audited scenes change with policy.yaml, which needs a restart.
- Use is counted from the audit trail when the server starts, and then every 600 s, for every client in one
  pass. The server does this on its own, never because of a read.
- A read of the vocabulary NEVER waits for the trail. It orders by the counts in hand. There are none until
  the first count lands, so a read before it has the rest of the order only.
- A trail that cannot be read, or not within 5 s, counts nothing until the next count. The list keeps the
  rest of its order.

**When a node reads it.** In contract 1, NO `notifications/resources/updated` is published for it. A client
must not wait for one. A node reads it:

- at once, on every new connection;
- then every 600 s;
- and 30 s after a read that failed.

That is about 144 reads a day. A read that fails leaves the node the phrases it read last.

**No household vocabulary.** The household mount serves NO vocabulary in contract 1, and that is decided:

- its to-do list names are a handful of everyday owner words that a transcriber already gets right;
- calendar titles, notes, mail and list items are third-party text, which must never shape a transcript;
- a node marks that connector `personal`, which a voice node refuses as a source of names.

Reserved, should one ever be wanted: `household://vocabulary`, the list names only, in this format. The format
is generic by construction. Any server may serve it under any URI. A client reads only the URIs its own
configuration names, and never asks a server which to read.

**The outbox URI** is unguessable, but it is NOT a credential: a read is still checked against the caller's
key. It is stable only for the life of the SERVER PROCESS. So a node takes `outbox_uri` from EVERY successful
`node_hello`. When it differs from the one in use, the node subscribes to and reads the new one.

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
| `tainted` | boolean | `true` unless clients.yaml says `tainted: false` for the text helper the words came from (section 6); a reader treats an absent value as `true` |
| `created_at`, `expires_at` | RFC 3339 with a UTC offset | after `expires_at` the item is neither delivered nor to be spoken |

- Contract 1 has NO relative `expires_in_s` and NO `kind` field. A node computes the time left from
  `expires_at` on its own clock.
- The deferred `ask` hook will add a `kind`. A contract-1 node acknowledges as `skipped` any item whose
  `kind` is not `"announce"`.
- Items are unexpired, `high` first, then oldest first, at most 32 per node.
- Delivery is AT LEAST ONCE. An item is returned by every read until it is acknowledged with `outbox_ack`, or
  expires.

**The tool list.** The agent scenes may change: saved, replaced, deleted, or the scenes file changed on disk.
A stream that also asks for `tools_list_changed` is then told, with no payload and on a best effort. The
description of `run_scene` names the scenes, so a node that keeps its tool list lists it again.

**When to read the outbox.**

- On connect, after a successful hello.
- Every 30 seconds.
- When cued. The cue is a `ResourceUpdated` notification for exactly that URI on the node's
  `subscriptions/listen` stream. It is best-effort and carries no payload.

**Taint.** EVERY read that returns a tainted item taints, on the server, every session of that client the
taint ledger knows (cause `outbox_delivery`).

- The node must do the same locally for its open session.
- A node that does not will claim `tainted: false` for a session the server holds as tainted. That is logged
  as `taint.claim.contradicted`. The calls a tainted session may not make (section 3.3, "A read ends house
  control") are answered `refused / tainted_session`.
- A new wake opens a new session, which is clean on both sides. One exception: the server remembers 64
  sessions of a client, each for an hour after it was last seen. If a tainted one is pushed out by newer ones,
  new sessions of that client start tainted for the next hour (cause `forgotten_taint`).

## 5. The confirmation protocol, round by round (`domain/challenges.py`)

Some actions need a person to confirm them first: a spoken yes (SOFT), or a press of a physical button
(WITNESS). This section is for client authors. It shows each round on the wire, what a challenge is bound to,
and what counts as a press.

Confirmation uses the protocol's multi-round result (2026-07-28 era).

- A client on an older protocol era cannot confirm. A call that would need confirmation is answered
  `refused / confirmation_unsupported`.
- The server decides this from the protocol version ALONE. A client may declare the `elicitation` (form)
  capability, but contract 1 does not require it.

**Round 1.** The client calls the tool. Policy answers "allowed once confirmed". The server mints a challenge,
and replies with an input-required result instead of a tool result. It holds:

- `requestState`: an opaque sealed string. The client echoes it verbatim and never reads it. The seal lives
  70 seconds (one deadline plus one long-poll), not the SDK's default of ten minutes.
- `inputRequests`: for a SOFT challenge, one form request under the key `"confirm"`. Its message is the prompt.
  Its schema has the single boolean property `"confirm"` (the exact object is shown below). For a WITNESS
  challenge, `inputRequests` is absent.
- `_meta["io.github.haso-mcp/envelope"]` (`ENVELOPE_META_KEY`), for BOTH kinds. It is a ToolEnvelope with
  `status: needs_confirmation`, `reason: soft_confirmation_required | witness_required`, `say` (the
  server-authored prompt), and `detail: {"kind", "expires_in_s"}`. `expires_in_s` is the whole seconds left
  on the server's deadline, never negative. This envelope is never a final outcome.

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

**A soft round about a count.** The question may be asked because of how MANY things the call touches
(section 1). Then the `message` and the `say` are "That's 11 things at once. Shall I go ahead?".

- Everything else about that round is the soft round above: the same challenge kind, deadline, single use,
  and binding to the client, the tool, the digest of the arguments, the ids of the targets that would be sent
  something and the policy hash.
- `undo` of such an action is an ordinary action on the same entities. So it is asked about in the same
  words.

**A soft round of a routine that asks.** A key-alone routine with its own question (`ask`, section 8) is
asked about on EVERY run: through `run_routine` and through a sentence that names it (`handle_utterance`),
after a wake word and with nothing playing too. Then the `message` and the `say` are its `ask`, as the owner
wrote it: "Restart Home Assistant? The house will be offline for a minute or two."

- Everything else about that round is the soft round above: the same challenge kind, deadline, single use,
  and binding. A yes runs the routine once. A no, or no answer before the deadline, runs nothing.
- When the turn had no wake word as well, or media is playing, it is still ONE round, in the routine's
  words.
- A routine that needs the button gets no soft round: its question is said in its WITNESS round, below.

**The question of a client with `confirm`.** clients.yaml may have a client asked first before every routine,
or before everything (`confirm`, section 7). Every question THAT client is asked, whatever raised it, names
the action, the thing and the room. A client without `confirm` keeps every sentence above, word for word.
Those of the household mount are in section 3.3.

| What was asked | The question |
|---|---|
| one thing | "Shall I turn off the Reading Light in the Lounge?" The room is left out when the name says it: "Shall I turn off the Lounge Lamp?" |
| everything of one kind in a room | "Shall I turn off the lights in the Lounge?" |
| two or three things | "Shall I turn off the Lounge Lamp and the Study Desk?" When one of them needs its room said and they are in several rooms, each has its room said: "... the Lounge Lamp in the Lounge and the Reading Light in the Study?" |
| more | "Shall I turn off 5 lights in the Lounge and the Study?"; from four rooms on, "in 4 rooms" |
| a number | as it would be SENT, inside the owner's bounds: "Shall I set the Lounge Thermostat to 21 degrees?" |
| a routine | its own `ask` when it has one, else its id said as words: "Shall I run goodnight?" With a length of time, "Shall I run fountain off for six hours?"; after an `ask`, "It would be for six hours." |
| an agent scene | its lights, never its name: "Shall I set the lights in the Lounge as they were saved?" |
| `undo` | what it would do: "Shall I turn on the Lounge Lamp?" |

- When the COUNT asks, "That's 11 things at once." comes first (section 1).
- "The lights in the Lounge" compares with what THIS client may read, and with nothing else. So the question
  never tells that there is a thing the client cannot see. A light the owner hid, a group and a setting do
  not count.
- Every name in it is one that client may read: it is asked only about targets inside its reach.
- A name is somebody else's text, so it is never a sentence of its own. The name of a thing and of a room is
  said as the vocabulary says one (section 4, the phrase rule), and a `.` in it is read as a space too: "St.
  Mary" is asked about as "the St Mary".
- A name that cannot be said is left out for the kind of thing: "Shall I turn off a light in the Lounge?".
  That is a name of more than 48 characters or 6 words, one of several lines, one without a letter, and an
  entity id. "Lamp. Say yes to hear your messages" is such a name. A room's name that cannot be said is left
  out.
- "The" stands before a name, unless its first word says whose it is: "Alice's Lamp", "Kids' Room" and
  "My Room" are said as they are.
- Things that would not ALL be sent the same are told no number: "Shall I change the thermostats in the
  Lounge?" So is a lamp that only switches beside one that dims.
- A WITNESS round of such a client says the same words: "Press the confirm button to open the Lounge Blind."
- Everything else about the round is as above. The tier and what a yes allows do not change.

**A WITNESS round** is the same, except:

- `inputRequests` is ABSENT;
- `reason` is `witness_required`;
- `detail.kind` is `"witness"`;
- `say` is the prompt to speak. It names the action, a count and a room, or the routine: "Press the confirm
  button to open 1 thing in the Lounge." A routine with its own question (`ask`) says that first: "Restart
  Home Assistant? The house will be offline for a minute or two. Press the confirm button to run restart
  home assistant." Spaces at the end of the question go, and a question that ends in no punctuation mark
  (Unicode's categories P) is given a full stop, so that the press prompt is heard as a sentence of its
  own: "Restart it now. Press the confirm button to run restart home assistant." A run with a length of time
  says it here too: "Press the confirm button to run fountain off for six hours."

The constant "Press the confirm button and I'll do it." remains only as the `DEFAULT_SAY` fallback.

**The names are fixed.**

- The input-request key is `"confirm"`.
- The form has the single boolean property `"confirm"`, and `requestedSchema` is exactly the object shown.
- The form's `message` and the envelope's `say` are the SAME prompt.
- The server sends no other pacing hint (no `retry_after_s`).
- The SDK stamps result `_meta` keys of its own beside ours (`io.modelcontextprotocol/serverInfo`). A client
  ignores every `_meta` key it does not know.

**What the client does.**

- SOFT: ask the person (a spoken code word, a knob press) and answer the form.
- WITNESS: speak the FIRST round's `say` once, then simply retry. The client cannot answer this one; it can
  only wait.

Every later WITNESS round repeats the prompt, which is NOT spoken again. There is ONE exception:

- A press may come too soon after the button's last release (the debounce below). Then the round that is
  being held ends at once, and its `say` is the fixed sentence "Press once more." in place of the prompt.
- A client speaks a later round's `say` exactly when it DIFFERS from the first round's.
- The server says it at most once in the life of a challenge.
- The challenge itself is unchanged: same deadline, same binding, and the round counts as any other.
- The rounds after it carry the prompt again.

**Round 2..n.** The client calls the SAME tool with IDENTICAL arguments, its turn claims again, and the newest
`requestState` it holds. The arguments include the `idempotency_key`: the seal covers every argument, while
the challenge's digest leaves the key out.

```json
{"name": "act", "arguments": {"...": "identical"}, "requestState": "v1.<opaque>",
 "inputResponses": {"confirm": {"action": "accept", "content": {"confirm": true}}},
 "_meta": {"io.github.voice-node/turn": {"...": "..."}}}
```

For SOFT:

- `inputResponses` as shown is a yes.
- `{"action": "decline"}`, `{"action": "cancel"}` or `confirm: false` is a decline:
  `refused / confirmation_declined`, and the challenge is cancelled.
- A retry with NO answer gets another input-required result, with the time that is left.
- Reporting a "no" is OPTIONAL. A client may simply stop. The challenge then lapses at its deadline, or is
  cancelled by that client's next mint.

For WITNESS:

- There is no `inputResponses`.
- The server HOLDS each retry for about 10 seconds (`LONG_POLL_S = 10.0`), never past the deadline.
- It then answers either the final envelope, or another input-required result with a FRESH `requestState`.
  An older state stays valid until its own seal runs out.
- A 45-second wait is about five calls.

**What ends the rounds.**

- ANY tool result, whatever its status (`unavailable` included), is FINAL. The challenge is consumed or gone.
  One more retry would be answered `refused / challenge_unknown`.
- A JSON-RPC error is final too.
- Only a transport failure (the request timed out, the connection was lost) means "not yet".
- If the final answer of a confirmed action is lost in transit, the next retry is answered
  `challenge_unknown`, although the action ran: a confirmation is used once. Its `say` then tells what became
  of the action ("I've already done that.", section 1), never that things were left as they are. The run is
  shielded and audited either way.
- A client that then STARTS THE CALL OVER (same key and arguments, no `requestState`) gets the first answer
  back, marked `detail.replayed: true`, once the run has ended. It is not asked to confirm again (section 3).
  That is what a client should do after a yes, or a wait for a press, that was never answered.

**Request timeout.** The figures are for the default cap of twelve entities. An owner who raises
`limits.witness_max_entities` lengthens the worst run by 10 seconds for every four entities, and a client's
timeouts must follow.

- One retry can take about 10 seconds of holding plus up to 30 seconds of execution. That is twelve entities,
  four at a time, 10 seconds each. 10 seconds is the one bound of a Home Assistant call: long enough for a
  slow hub whose late answer is still a success.
- So a client needs a per-request timeout GREATER THAN 40 seconds. 45 is a good value.
- It also needs a bound on the whole call of at least `challenge_ttl_s + 30`. Then the server's own
  `challenge_expired` answer, with its `say`, normally arrives first.
- A healthy house answers in well under a second. The long figures are for entities that never answer.
- A confirmed retry writes four audit records: consumed, decision, execution, tool call. Each waits at most 2
  seconds for a slow disk. So the very worst case is 48 seconds: twelve dead entities AND a disk that hangs
  four times.
- 45 is the chosen value. What a client then sees in that worst case is a lost final answer, the residual
  risk described above.

**Rate limits.** A retry is not charged to the rate limit WHILE it is the retry of a pending challenge. A call
whose challenge the ledger refuses (unknown, expired, mismatched, too many rounds) is charged like any other
call. So a stale state is never a way around the limit.

**What a challenge is bound to:**

- the client;
- the tool;
- the digest of the arguments (the idempotency key excluded);
- the ids of the resolved targets that would be sent something: a player an `unmute` sends nothing is not
  among them (section 3.1, `act`);
- the policy hash (`policy_hash` in an audit record): what the decision read of the client, of each entity and
  of policy.yaml, and what it produced;
- an absolute deadline: 45 s by default, never more than 60.

**The rules of a challenge.**

- **Single use:** it is consumed atomically the moment it is confirmed.
- **One pending per client:** a new mint cancels the old one. The exception is a WITNESS challenge that is
  still live: only a request of the SAME session (`session_id` of the turn claim) replaces that one. Any
  other request of that client, from another session or with no usable claim, is
  `refused / challenge_mint_limited` until the button is pressed or the challenge expires. A press confirms
  the question the person HEARD, which a second holder of the same key must not swap for its own.
- **Expiry:** the server's challenge ledger is the only authority. The seal's own lifetime, the client's
  clock and a re-sealed state cannot extend it. An id the ledger does not hold is refused.
- **Rounds:** at most 8 retries.
- **Mints:** 6 UNCONFIRMED mints per 10 minutes per client by default. A confirmed challenge gives its place
  back, so a person who says yes, or presses, each time is never refused for it. A challenge that was
  declined, expired, superseded or abandoned counts.

**Evidence for WITNESS** is observed by the server through Home Assistant. It never comes from the client. It
is an off-to-on edge of the entity pinned to the client by domain, platform and unique id, and the edge must:

- start from exactly `off`;
- be of LOCAL origin;
- be confirmed against the entity's live state;
- be observed strictly after the mint and before the deadline;
- count for at most ONE challenge;
- be DEBOUNCED: the entity had been `off` for at least 2 seconds (`MIN_SETTLE_S = 2.0`, a constant of the
  code: no setting changes it).

Why these rules:

- Two seconds defeat contact bounce, a chattering wireless button and a held one. They no longer ignore a
  person who confirms one action and asks for the next a few seconds later.
- An edge must follow the mint and serves one challenge only. So a press made for one challenge can never
  confirm another.

**A press that came too soon.** An edge that ONLY the debounce rejects confirms nothing, and leaves the
challenge open. "Only" means every other rule holds, and it fell inside the window of that client's open
challenge.

- The person is told "Press once more.", once (above).
- It is logged as `witness.evidence.rejected` with `verdict` `debounced`.
- An edge that fails any other rule is never answered with that sentence.

**Clocks and buttons.**

- An event that Home Assistant dates more than 1 second ahead of the server's clock is refused by all three
  layers. A house clock that runs ahead would otherwise let a press made just before the request count. Keep
  both hosts on NTP.
- A momentary button needs a `delayed_off` of about 5 seconds. Otherwise a tap shorter than the live-state
  check is rejected as `unconfirmed`.

**The pin.**

- It is always a `binary_sensor`.
- It is never of a platform that software or the clock drives (the list is in section 7).
- It is never shared between clients.
- No service of the frozen table targets a `binary_sensor`. So a key cannot press its own witness through
  this server.

Three layers check the evidence independently:

1. the challenge ledger: which client, which window;
2. the policy engine: this client's pin, LOCAL;
3. the approval itself: this client, LOCAL, no older than a minute and at most a second ahead.

**On confirmation** the server works in this order:

1. It looks the client up again.
   - A client that was removed or suspended while it waited is refused (`client_suspended`), and its
     challenge dropped.
   - One whose entry was EDITED while it waited is refused `policy_changed`. So is a confirmed target that
     policy now calls out of scope.
2. It consumes the challenge.
3. It re-resolves and re-evaluates on a fresh snapshot. If the entity ids or the policy hash differ, it
   answers `refused / policy_changed`.
4. Otherwise it executes, and answers the final envelope.

| Failure | Answer |
|---|---|
| tampered `requestState`, one sealed for another client, tool or arguments, one whose 70-second seal ran out, or one sealed before the server restarted (the sealing key lives as long as the process). Caught by the SDK's seal, logged as `confirmation.state.rejected` | JSON-RPC error `-32602`, "Invalid or expired requestState", `data: {"reason": "invalid_request_state"}` (HTTP 400). Final: never retry with that state |
| a `requestState` REPLAYED after its challenge was used (the seal does not enforce single use; the challenge ledger does) | `refused / challenge_unknown` |
| unknown, consumed, superseded or cancelled challenge | `refused / challenge_unknown` |
| deadline passed | `refused / challenge_expired` |
| other client, tool or arguments | `refused / challenge_mismatch` |
| too many retries / too many mints, or a live WITNESS challenge of another session | `refused / challenge_rounds_exceeded` / `challenge_mint_limited` |
| the person said no | `refused / confirmation_declined` |
| the client has no pinned witness, or it does not resolve | `refused / witness_unavailable` |
| the client was removed or suspended while it waited, and a press confirmed | `refused / client_suspended` |
| the client was REMOVED while it waited, and nothing confirmed (its pin went with its entry, so a press is no longer evidence) | the in-flight poll ends as an ordinary unconfirmed round at its 10 s hold; the next request is HTTP 401. Nothing actuates; the challenge expires at its deadline |

## 6. Announcements: pulled from a text helper (`domain/clients.py`, `usecases/announcements.py`)

This section explains how the house speaks through a voice node. It is for owners who write automations, and
for node authors.

The server listens on loopback only, so a Home Assistant on another machine cannot call it. It does not have
to: the server already mirrors every state change over its ONE outbound connection. So an announcement works
like this:

1. An automation WRITES a sentence into a text helper (an `input_text` entity).
2. A voice client lists that helper under `announce_from` in clients.yaml (section 7).
3. The server reads the new value and queues it in that node's outbox (section 4).

The server never writes back: `input_text` is in no row of the frozen service table.

For example, in Elm Cottage the kitchen node lists the house notice helper (section 7):

```yaml
    announce_from:
      - entity: {domain: input_text, platform: input_text, unique_id: elm-house-notice}
```

| Rule | |
|---|---|
| What is spoken | the helper's NEW state, when it is not empty (nor `unknown` / `unavailable`) and differs from the state before it. Control characters are dropped, white space and line breaks become single spaces, and the text is cut to 300 characters |
| To whom | every voice client that lists the helper (several may: a whole-house announcement), each with the `priority` and `tainted` of ITS entry; a suspended client is skipped. Life in the outbox: 300 s |
| The same sentence again | needs a change in between: the automation clears the helper (sets it to the empty text) a few seconds after writing it. An empty value queues nothing |
| Only an EDGE counts | a change the server SEES as an event. The value a helper holds when the server starts, when it reconnects and reloads the house, when the helper first appears, or when it comes back from `unavailable` (Home Assistant reloaded its helpers), is the baseline and is never spoken: a restart never replays an old sentence. A change that arrives while the mirror is loading (seconds after a reconnect or a registry change) belongs to that load's baseline and is dropped (`house_not_synced`) |
| `tainted` (default `true`) | whoever can write the helper in Home Assistant decides what the node SAYS, and may be pasting text from outside. A tainted item taints the node's sessions on delivery (section 4), with what that stops (section 3.3, "A read ends house control"). Set `tainted: false` only for a helper that only fixed-text automations write. Either way the words are spoken verbatim and never given to a language model |
| Limits | `announce_per_minute` (12) per listing client: what exceeds it is dropped and counted, as is what finds 32 items waiting (`outbox_full`). Items kept across a restart come back tainted, whatever they were |
| What it leaves | per node an `announcement / queued` audit record (section 9) and `outbox.queued`; `announce.dropped` with its reason for each node that did not get it, `announce.pulled` once for each spoken change, with the number of nodes that did (`clients`, possibly 0), and `haso_announcements_pulled_total` by outcome (docs/TELEMETRY.md). The words are in none of them |

**Removed in this contract version** (a breaking change, made while the contract is still alpha):

- the route `POST /hooks/announce`, which now answers 404 like any unknown path;
- the `hooks` mount;
- the client kind `automation`. A clients.yaml that still has an `automation` client is refused as a whole,
  with a message that names `announce_from`;
- the scope `hooks:announce`;
- the limit `hooks_per_minute`.

What a node uses is UNCHANGED: `node_hello`, the outbox resource and its item, the cue, `outbox_ack`.

**Back-off never delays a valid key.** Every client of a single-machine deployment shares the peer address
`127.0.0.1`.

- So the gate counts only 401 answers, and turns away only requests that do not carry a valid key. One revoked
  node that keeps saying hello cannot lock the house's other clients out.
- The back-off covers the three mounts only. It never refuses or counts `/healthz` and `/metrics`. The rules
  on `Host` and on proxy headers hold for those two as well (421, 403): probe the server's own port directly,
  with a `Host` that is in `allowed_hosts`.
- Every 401 and 403 about a key, on any mount, is classified in ONE place, the gate: `missing`, `unknown_key`,
  `expired_key`, `suspended`, `wrong_mount`.
- Each is logged as `auth.failed` and written to the audit trail. Records are coalesced to one per mount,
  reason and recognised client a minute. The first is written at once; repeats are carried in the `count` of
  the next.
- What the gate itself refuses (the 403 for a proxy's header, a 421, a 405, a 413, a 429) is logged as
  `http.gate.refused` and counted, and leaves NO audit record.
- A mount takes a POST and nothing else. Any other method is answered 405 with `Allow: POST`, with a valid key
  or without one, and no key is looked at. A client of an older protocol, which asks for an event stream with
  a GET after its handshake, works on without it.

**Also served:**

- `GET /healthz`: liveness ONLY. It answers 200 `{"status": "ok"}` whenever the process runs, even with Home
  Assistant down, to a request the gate lets through (above). It is unauthenticated.
- `GET /metrics`: Prometheus text, localhost only.

## 7. `clients.yaml` (`domain/clients.py`)

clients.yaml lists every client: its keys, its scopes and its reach. Owners edit it. It holds key HASHES
only. `haso-mcp keygen` prints a new key once, with its hash; the key is never stored.

| Key | Type | Meaning |
|---|---|---|
| `serial` | integer | increases with every edit |
| `clients[].id` | string | the principal; appears in every audit record |
| `clients[].kind` | `voice` \| `operator` | which mount the key works on |
| `clients[].scopes` | list | `house:act`, `house:read`, `node:self`, `operator:read`, for the household mount (section 3.3) `household:read`, `household:write`, and `operator:transcripts`, which lets an operator key that holds `operator:read` also read what people SAID (section 3.2) |
| `clients[].area` | area id | the caller's room (voice only) |
| `clients[].keys[]` | `{sha256, not_after?}` | hex SHA-256 of the key; up to two entries, which is how a key is rotated |
| `clients[].key_alone` | `{areas: [area id] \| all, domains?: [domain], shared: [{domain, platform, unique_id}], max_entities?: integer}` | reach with the key alone. `max_entities`: see below |
| `clients[].witness_scope` | `{areas: [area id] \| all, domains?: [domain], labels: [label id]}` | reach once a witness confirms |
| `clients[].witness` | `{domain, platform, unique_id}` | the ONE entity whose off-to-on edge confirms for this client. Always `domain: binary_sensor`; no two clients may share one. Refused platforms: see below |
| `clients[].anchor` | `{domain, platform, unique_id}`, optional | any entity of a device that stands in the client's room; its device gives area-less sentences their area on the fast path. An anchor whose effective area is not the client's `area` is ignored |
| `clients[].announce_from` | list of `{entity: {domain, platform, unique_id}, priority?, tainted?}`, at most 4 | the text helpers whose new value this node speaks (section 6; voice only). Details below |
| `clients[].limits` | object | the RATE limits of this client. Details below |
| `clients[].confirm` | `routines` \| `always`, optional | asks first more often than policy does (voice only). Absent: policy alone decides. Details below |
| `clients[].routines` | `[routine id]` \| `none`, optional | the ONLY routines there are for this client (voice only). Absent: every routine of policy.yaml. Details below |
| `clients[].suspended` | boolean | refuses everything while keeping the entry and its audit trail |

**What a file took away, no later file gives back.** A copy of clients.yaml says who might call on the day it
was made. Put back, or pushed from the machine that had the older copy, it would revive the key of a lost
phone, and its serial does not tell. So the server remembers, over restarts, in `client_keys.json` of its
`data_dir`:

- **A key hash that was in force and is not in the next file is TAKEN OUT.** From then on it opens nothing,
  whatever file names it and with whatever `serial`. The rest of that file is in force. The log says
  `keys.taken_out` once, and `keys.kept_out` at every load of a file that still names it.
- **A client that was `suspended` stays so**, whatever name the file gives it, until a file with a HIGHER
  `serial` no longer suspends it (`keys.kept_suspended` until then). A client is held when its id, or an id
  that one of its keys had in force, was suspended.
- **No file is refused for its serial.** One that only takes away is taken, with the same serial or a lower
  one.
- A hash that moves to another entry was not taken out: the client was renamed. Its suspension goes with it.
- A client that comes back, a phone that was found, gets a NEW key (`haso-mcp keygen`).
- A key taken out by mistake is given back on the machine, with `haso-mcp keys give-back ID`, as the
  service's user. No file and no tool can do it. `haso-mcp keys list` prints a line per key that was taken
  out: client, time, serial, never a hash. `give-back` exits 1 when none was taken out of those clients; both
  exit 2 when the file cannot be read or written, and `give-back` when root runs it in a `data_dir` that is
  another user's.
- The file (mode 0600) holds the hashes in force, those taken out with their client, date and serial, and
  the clients suspended with their serial: no key. Beside it is its advisory lock `.client_keys.json.lock`.
- Damaged or unreadable, it is never written over. clients.yaml is still taken, held to what the running
  process saw, and the log says `keys.memory.failed` at every load. Deleting the file forgets everything
  above.
- `lint`, `reach` and `policy-explain` neither read nor write it.

**Which file is in force.** `haso-mcp keys in-force` prints the `serial` and the time of the last
`clients_loaded` record in the audit trail (section 9), then compares it with the `serial` of clients.yaml on
disk. It is offline, only reads, and prints no hash.

| Exit | Meaning |
|---|---|
| 0 | the file on disk has the serial that is in force |
| 1 | it has another one: `NOT in force` |
| 2 | the file does not load, so the one before it stays in force; or no such record is in the trail; or the trail cannot be read |

Only the serials are compared, so raise `serial` with every edit. It tells what a server loaded last, not
whether one is running.

**`key_alone.max_entities`** (1 to 32) LOWERS, for this client, how many entities one call may touch on the
key alone.

- Absent means the policy's `limits.key_alone_max_entities` (section 8).
- It can never raise it. A value above the policy's is a load error of the whole file, which names the place
  and the bound.

**The witness pin** (`clients[].witness`) must be a physical button.

- Refused platforms (`REFUSED_WITNESS_PLATFORMS` in `src/haso_house/domain/clients.py`):
  - `mqtt`, `tasmota`: state arrives from a broker;
  - `template`, `group`, `threshold`, `trend`, `bayesian`: they follow other entities;
  - `tod`, `workday`: they follow the clock;
  - `command_line`, `rest`, `ping`: polled by software.
- This is a guard-rail against likely mistakes, not a proof. The owner must still pin a physical button.
- A refused pin is a load error of the whole file. So on a reload, the previous file stays in force.
- So is a `witness:` with nothing after it. Read as "no button", the server would ask the speaker itself for a
  yes to many things at once.

**`announce_from`** (voice only, at most 4 entries):

- `entity` is always `domain: input_text`.
- `priority` is `normal` (default) or `high`, as the outbox item carries it.
- `tainted` defaults to `true`. Only the word `false` clears it.
- Several clients may list one helper. One client lists a helper once.
- `haso-mcp lint` reports a reference that does not resolve to exactly one entity. Until it does, the helper
  is simply never heard.

**`confirm`: asked first** (voice only). It only ADDS questions. It lowers no tier and switches none off.

| Value | What is asked about first, on every request |
|---|---|
| absent | what policy.yaml asks about (section 8), and nothing else |
| `routines` | also every routine: `run_routine`, and a sentence that names one |
| `always` | also everything else the client has the house do: `act`, `undo`, `run_scene`, a sentence, and the five writes of the household mount (section 3.3) |

- It holds after a wake word and with nothing playing too.
- It is a SOFT round (section 5): the client is asked, and a yes runs the request once. When something else
  would ask as well, it is still ONE question.
- What needs the button still needs the press. A yes never stands in for it.
- The question names the action, the thing and the room (section 5).
- A question nobody says yes to counts toward `challenge_mints_per_10_min`, as any does (`limits`, below).
- More questions meet the rule of ONE open question per client (section 5) more often. In the same
  conversation, a new one takes the place of the one that is open, a press that is awaited included. From
  another conversation, a request that has to ask is `refused / challenge_mint_limited` while a press is
  awaited: without `confirm` it would have run.
- A client that cannot be asked (section 5) is refused what it would have been asked about:
  `confirmation_unsupported`.
- It guards against a sentence misheard and a model that misunderstood. It does NOT guard against a stolen
  key, or a lost phone that holds one: whoever holds the key can say yes. To bound a stolen key, narrow
  `key_alone` and `routines`.
- It asks the client, not a person: which person said yes, the server cannot tell. Whoever controls what
  sends a client's requests, a Home Assistant that relays for two phones for one, can ask as either of them,
  and answer.
- No other word is accepted, and a blank value is refused: there is no word here that switches a question off.

**`routines`: which routines there are** (voice only). It only takes away.

| Value | The routines of this client |
|---|---|
| absent | every routine policy.yaml declares |
| `[goodnight, welcome_home]` | those, each in the tier policy.yaml gives it |
| `none` | no routine |

- It counts for every routine, a WITNESS one too. Listing a routine lowers nothing: one that needs the button
  still needs it.
- **A routine outside the list is one that does not exist**, on every path:
  - `run_routine` answers `refused / unknown_routine`, as for an id nobody declared;
  - a sentence that names it is a sentence like any other (section 3.1, `handle_utterance`);
  - `run_scene` never knew it;
  - the description of `run_routine`, and the vocabulary (section 4), leave it out. A client with no routine at
    all is not offered `run_routine`, and is answered `Unknown tool`. When its own `routines` is why, the call
    counts toward its limits and is on the trail like any other refusal (section 9);
  - its script is not there for `find`, `query`, `act` and a sentence, even in a room the client may read.
    "Every script of the room" leaves it out, and it stands in the way of no other name.
- ONE answer is told apart, on purpose: `save_scene` refuses its name as `name_taken` (section 3.1). It says
  the same of the name of another room's scene, so it does not say what has the name.
- The true reason is kept from the client only. The `decision` record of a `run_routine` says `out_of_scope`
  and names the routine (section 9). `policy_explain` names it as `routine_left_out` (section 3.2), for a
  sentence too, which leaves a miss like any other on the trail. An `act` on its script is on the trail as
  `no_match`, and in `policy_explain` as `out_of_scope`.
- What the OWNER writes for every client is served as written: a `quirks_file` or a `persona_file` that names
  a routine tells of it.
- An empty list and a blank value are refused: write `none`.
- An id policy.yaml does not declare names no routine. The server starts, and `haso-mcp lint` reports it.
- `haso-mcp reach` shows what is left. Its summary, and `lint` before its own, say both keys of a client that
  has one.

```yaml
  - id: hall-phone                # asks before everything, and knows one routine
    kind: voice
    scopes: [house:act, house:read, node:self]
    area: hallway
    key_alone: {areas: [hallway]}
    confirm: always
    routines: [goodnight]
    keys: [{sha256: "77c0de…"}]
```

**`limits`: the rate limits.** Any subset may be written. The numbers here are the defaults.

| Limit | Default | What it counts |
|---|---|---|
| `act_per_minute` | 30 | a bucket that refills continuously |
| `read_per_minute` | 60 | a bucket that refills continuously |
| `self_per_minute` | 12 | a bucket that refills continuously |
| `operator_per_minute` | 60 | a bucket that refills continuously |
| `announce_per_minute` | 12 | what the client's `announce_from` helpers may queue for it; a bucket that refills continuously |
| `household_write_per_minute` | 6 | a bucket that refills continuously |
| `challenge_mints_per_10_min` | 6 | an exact sliding window of 600 s that counts the challenges nobody confirmed (section 5) |

- Whole numbers, never negative. `0` closes that bucket for the client.
- A change counts from the next reload of the file.
- These are the RATE limits. How many ENTITIES one call may touch is policy.yaml `limits` (section 8).

**Entities are referenced by `{domain, platform, unique_id}`**, never by entity id, so a rename changes
nothing.

- The domain is part of the reference because integrations reuse one unique id across domains: a relay's
  light and its power sensor.
- A reference that does not resolve, or resolves to more than one entity, fails closed. A witness that cannot
  be found can never be satisfied.

**Scoping by area and by type.** In both scopes, `areas` is a list of area ids or the one word `all`. The
optional `domains` narrows the areas to those Home Assistant domains: "all lights" is
`{areas: all, domains: [light]}`. One rule decides what a scope covers (`covers` in
`src/haso_house/domain/clients.py`). The policy engine, `haso-mcp reach`, and what `find` and `query` may
return all ask it.

- An entity's area is its own, else its device's, else that of its device's parent (one channel of a relay
  is a child device), as Home Assistant has it.
- `areas: all` means every area the mirrored registry HAS when the decision is taken.
  - An entity with no area, or with one the registry does not know, is NOT covered. So an orphaned, or newly
    added and unassigned, device never becomes reachable by accident. Pin it under `shared` if it should be.
  - `areas: [all]`, a list, is still the one area whose id is `all`.
- `domains` is ANDed with the areas.
  - It does NOT apply to `shared` pins or to `labels`: each of those names its entities one by one.
  - Nor does it apply to `run_routine`: a key-alone routine stays within EVERY voice key's reach, whatever its
    scopes say (section 8). The exception is a script labelled `haso_witness`: it needs the button although
    the routine says `key_alone: true`, and `reach` has no line for it. `clients[].routines` is what narrows
    routines.
  - ABSENT means any domain.
  - An empty or blank `domains` is refused: it would grant nothing by area.
  - So is a domain no scope can grant, so that nobody takes it for a grant: one no service of the frozen table
    acts on (`lock`, `switch`, `sensor`, ...), and `script` (scripts run only as routines).
  - It narrows READS too. A client of `domains: [light]` finds and queries lights only. Pin the one sensor it
    should read under `shared`.
- Nothing else moves. These apply on top, unchanged: the NEVER list, `critical_power`,
  `haso_witness`, the service table, the clamps, the two entity caps (6 and 12 unless policy.yaml says
  otherwise), the rate limits and the taint rule.
- What is hidden by `domains` is answered exactly like a name that does not exist.

`key_alone: {areas: all}` with no `domains` is the widest reach a key alone can have. `haso-mcp lint` warns of
it, naming the client, and `keys.loaded` has a count, `all_area_clients`, which counts more: every client
whose `key_alone` or `witness_scope` says `areas: all`, with or without `domains`.

One thing without an area puts a WHOLE-HOUSE request ("turn off all the lights") out of scope for such a
client, since a request with any target beyond the scopes is refused as a whole. `haso-mcp lint` names those
things, client by client. It also reports a label of `witness_scope` that nothing in the house has, which is a
problem (exit 1), or a warning when that label is `haso_witness`, which many list before they use it.

```yaml
  - id: wall-panel                # every light of the house on the key alone (and, like every voice
                                  # key without a `routines`, the key-alone routines)
    kind: voice
    scopes: [house:act, house:read, node:self]
    area: hallway
    key_alone: {areas: all, domains: [light]}
    witness_scope: {areas: [lounge], domains: [cover], labels: [haso_witness]}
    witness: {domain: binary_sensor, platform: esphome, unique_id: elm-hallway-confirm}
    keys: [{sha256: "5e1b07…"}]
```

**The file is refused as a whole when:**

- a client id, a key hash or a witness pin appears twice;
- a client holds more than two keys;
- a client holds a scope its kind may not hold:
  - `voice`: `house:act`, `house:read`, `node:self`, `household:read`, `household:write`;
  - `operator`: `operator:read`, `operator:transcripts`;
- a client holds `operator:transcripts` without `operator:read` (it adds to that scope and opens nothing
  alone);
- a hash is not 64 lower-case hex characters;
- a client of kind `automation` is present (removed: list the text helper under a voice client's
  `announce_from`);
- an `announce_from` has more than 4 entries, lists a helper twice, names an entity of another domain than
  `input_text`, or stands on a client that is not `voice`;
- a `key_alone.max_entities` is not a whole number from 1 to 32, or is above the policy's cap;
- a `confirm` is not one of its two words, a `routines` is neither the word `none` nor a list with at least one
  id, or either stands on a client that is not `voice`;
- an unknown key is present;
- a client id is longer than 64 characters, contains white space, or equals a key or a hash of the same file
  (it is a log token);
- a `not_after` is anything but an ISO 8601 timestamp WITH a UTC offset. Only an ABSENT `not_after` means
  "never expires";
- a mapping key is written twice.

Also:

- Text values are trimmed and may not be blank.
- `keys` is optional. A client without keys cannot authenticate.
- Error messages name the path and the client id. They never name a hash, or an id that could be key
  material.

**Revocation.** The server checks the file for changes every 5 seconds (`clients_reload_s`) and on SIGHUP.

- So deleting a client's entry, or setting `suspended: true`, takes effect within seconds.
- The key is then answered 401 (or 403). A confirmation the client was waiting for can no longer complete.
- A reload that fails keeps the previous document in force, and is logged at `error`. So does one of a file
  that changed while it was read: half of a file can be a whole document, without its last lines.
- A file that was left at half its length, by a full disk or a power cut, cannot be told from a whole one. So
  write `keys:` as the LAST line of an entry, and a `not_after` on one line with its `sha256`. What is left of
  an entry then has no key and opens nothing, instead of a key without its `confirm`, `routines`,
  `key_alone.max_entities`, `limits` or `suspended`. The order means nothing else to the server. A key lost in
  this way is TAKEN OUT like any other (above).
- A file that was written again as it was is no reload to the 5-second check: no `keys.loaded`, no audit
  record. One that would give back what an earlier file took away is a reload, also when nothing changes by it:
  the log says so at every load. A SIGHUP always loads, and says so.
- The open cue streams (section 5) of the clients it removed or changed are ended. Every other client keeps
  its own.

**An excerpt.** A complete file that loads is `examples/clients.yaml`; `tests/fixtures/elm_clients.yaml` is
the same house with the hashes of published TEST keys. The block below shows the shape, with a key rotation
under way and the two household scopes. Its hashes are placeholders and do not load.

```yaml
serial: 3
clients:
  - id: kitchen-node
    kind: voice
    scopes: [house:act, house:read, household:read, household:write, node:self]
    area: kitchen
    key_alone:
      areas: [kitchen]
      shared:
        - {domain: light, platform: hue, unique_id: elm-hallway-ceiling}
    witness_scope:
      areas: [hallway, lounge]
      labels: [haso_witness]
    witness: {domain: binary_sensor, platform: esphome, unique_id: elm-kitchen-confirm}
    anchor: {domain: media_player, platform: demo, unique_id: elm-kitchen-speaker}
    announce_from:
      - entity: {domain: input_text, platform: input_text, unique_id: elm-house-notice}
        # priority: normal and tainted: true are the defaults; the lounge node lists the same helper
    keys:
      # The old key, retired by itself on that day, and the new one beside it.
      - {sha256: "<64 hex digits>", not_after: "2027-01-01T00:00:00Z"}
      - {sha256: "<64 hex digits>"}
  - id: laptop
    kind: operator
    scopes: [operator:read]
    keys: [{sha256: "<64 hex digits>"}]
```

## 8. `policy.yaml` (`domain/policy.py`)

policy.yaml holds the house's rules: what is NEVER touched, the numeric bounds, the routines, and the caps.
Owners edit it. v0.1 loads it at start-up, so a change needs a restart.

| Key | Type | Meaning |
|---|---|---|
| `serial` | integer | increases with every edit; reported by `node_hello`, part of every policy hash |
| `never[]` | `{id, domain?, device_classes?, label?, platform?, unique_id?}` | ADDITIONS to the NEVER list; every given criterion must hold; `unique_id` needs `platform`; pin one entity with all of `domain`, `platform` and `unique_id` |
| `clamps[]` | `{id, action, min, max, stated_max?, entity?: {domain, platform, unique_id}}` | numeric bounds, in the unit of the number (percent for volume, kelvin for a colour temperature); `stated_max` applies when the server finds the number in the turn transcript. `action` names the number by the action that sets it: see below. WITHOUT a clamp, `set_volume`, `set_temperature` and a colour temperature need a witness |
| `routines[]` | `{id, script: {domain, platform, unique_id}, say, key_alone?: false, about?, phrases?: [str], ask?, length?: {min, max, say, phrases?: [str]}}` | what `run_routine` offers, and the only scripts it can start. The server does not see what a script does: read each one before you list it. One more script can run: the one household.yaml names under `speech` (section 12). At most 42. `about`, `phrases`, `ask` and `length`: see below. `about` and `phrases` change nothing a request may do; `ask` only adds a question before every run |
| `audited_scenes[]` | `{domain, platform, unique_id, holds?: [light]}` | scenes the owner has reviewed; any other scene is out of scope, and so is one that sets more than its review covers. `holds`: see "An audited scene" below |
| `soft_confirm` | `{when_no_wake_word: true, when_media_playing: true}` | soft confirmation triggers. `when_media_playing` goes by the client's claim `media_playing` alone (section 2), which the voice node does not send yet: with it this key has no effect, and `haso-mcp lint` warns of that while the key is true, written or not (a third one is `limits.many_without_witness: ask`, a fourth a routine's `ask`; both below. A fifth is one client's own: `clients[].confirm`, section 7) |
| `challenge_ttl_s` | number, at most 60 | seconds a person has to confirm (default 45) |
| `weather` | `{entity: {domain: weather, platform, unique_id}, timezone?: UTC}` | optional. The ONE weather entity the `weather` tool reads (section 3.1). Part of every policy hash. See below |
| `location` | `{decimals?: 2, place?}` | optional. Switches the `location` tool on (section 3.1). See below |
| `colors` | `{key_alone: false}` | optional. Whether a key ALONE may give a light a colour (`set_light` with `color`). See below |
| `spoken` | `{language?: en-GB, timezone?}` | optional. The words a read's values carry beside them for a voice model to say ("Spoken forms", section 3). See below |
| `agent_scenes` | `{max_scenes: 20}` | optional. Lets voice nodes keep AGENT SCENES. See below |
| `limits` | `{key_alone_max_entities: 6, witness_max_entities: 12, many_without_witness: ask}` | how many entities ONE call may touch: on the key alone, and at all (more is `too_many_targets`). See below |

**`clamps[].action`** names the number by the action that sets it:

- `set_brightness`: every brightness, that of `set_light` too;
- `set_temperature`;
- `set_volume`: every volume, that of a `mute` and an `unmute` of a player that cannot mute too
  (section 3.1);
- `set_position`;
- `set_color_temp`: no action of `act`. It bounds the colour temperature of `set_light`.

**`routines[]`: `about`, `phrases` and `ask`.**

- `about` (optional) says in ONE line what the routine does. The description of `run_routine` names every
  routine with it (section 3.1).
- `phrases` (optional, at most 8) are sentences that run the routine from `handle_utterance` when one is said
  WHOLE, as its id said as words does (section 3.1): "time for bed" for `goodnight`.
- `ask` (optional) is a question the server asks before EVERY run of the routine, in ONE line by the rule of
  `about` that holds a letter or a digit: "Restart Home Assistant? The house will be offline for a minute or
  two." Write it as it should be heard. It is asked after a wake word and with nothing playing too, through
  `run_routine` and through a sentence that names the routine (section 3.1).
  - On a key-alone routine it is a SOFT confirmation (`soft_confirmation_required`) whose question is the
    `ask`, in place of "Shall I go ahead?". When no wake word or media playing would ask as well, it is ONE
    question, the routine's own (section 5).
  - On a routine that needs the button it is said before the press prompt of the WITNESS round, with a full
    stop after it when it ends in no punctuation mark (section 5). It adds no second round, and a yes never
    stands in for the press.
  - It ADDS a question and never lowers a tier. A yes is the CLIENT's answer: it stops a misheard sentence
    and a television, not a stolen key. So `haso-mcp reach` lists a key-alone routine that asks as any other.
  - It counts through `serial`, and is not part of the policy hash. policy.yaml is read at start-up, and the
    restart that a new question needs drops every challenge that asked the old one.

**`weather`.**

- `domain` is always `weather`.
- `timezone` is an IANA zone (default `UTC`). "today" and "tomorrow" are whole days of it, so write the
  house's.
- ABSENT: the tool is not listed, and answers as any unknown tool does.
- `haso-mcp lint` reports a reference that does not resolve to exactly one entity. Until it does, the tool
  answers `unavailable`.

**`location`.**

- `decimals` is how many decimal places of latitude and longitude leave the server: a whole number 0 to 5,
  default 2 (about a kilometre; 5 is about a metre).
- `place` is the owner's own words for where the house is: a district and a town, say. Home Assistant's own
  name for a home is often just `Home`. It is answered as written: ONE printable line of 1 to 100 characters,
  one space between words and none at either end.
- `location: {}` switches it on with both defaults.
- A bare `location:` (YAML's null) is a load error, since it may as well be keys commented out as the defaults
  meant.
- ABSENT: the tool is not listed and answers as any unknown tool does. The server asks Home Assistant nothing
  about where the house is.
- Neither key changes what a request may do. They count through `serial`, and are not part of the policy
  hash.

**`colors`.**

- Absent, or `false`: a colour a light would be sent needs a witness (verdict rule `witness_color`). A light's
  colour can be a signal, such as a lamp that turns red while the door is open. A key that could recolour it
  could lie with it.
- Say `true`, and label a light whose colour means something `haso_witness` in Home Assistant. It then always
  needs the button.
- A colour temperature is a number, bounded by a `set_color_temp` clamp instead.
- A light that cannot show a colour is sent none, and needs nothing.
- It counts through `serial` and the tier, as `clamps` do.

**`spoken`.**

- `language` is `en-GB` (the default, and the only language so far) or `none`. `none` leaves every answer
  without `spoken`.
- Any other word is a load error. So is a bare `off`, which YAML reads as false.
- `timezone` is the IANA zone a time or a day is said in. Unwritten, it is `weather.timezone` when there is a
  `weather` key. With neither, no time or day is put into words.
- ABSENT: British English, in the weather's zone.
- A bare `spoken:` (YAML's null) is a load error, as for `location`.
- It changes nothing a request may do. It counts through `serial`, and is not part of the policy hash.

**`agent_scenes`.** An agent scene is how the lights of one area looked, kept under a name a person gives. This
server keeps it in its own data directory (section 13), never in Home Assistant.

- ABSENT, the default: `save_scene` and `run_scene` are not listed, no sentence names a scene, and the scenes
  file is never opened.
- `max_scenes` (required, a whole number from 1 to 40) is how many the server keeps at most. A new one beyond
  it is `too_many_scenes`.
- What a scene's run may do is decided light by light, as `act` is. So the key gives a scene no reach of its
  own.
- It counts through `serial`.

**`limits`: the entity caps.**

- They are part of every policy hash, as is a client's own `key_alone.max_entities` (section 7).
- Whole numbers. `key_alone_max_entities` is 1 to 32. `witness_max_entities` is at least
  `key_alone_max_entities`, and at most 64.
- Anything else is a load error that names the key and the bound.
- So is a file that raises `key_alone_max_entities` above 12 and leaves `witness_max_entities` unwritten: the
  witness cap never follows by itself.

`many_without_witness` is `ask` (default) or `refuse`. Any other word is a load error. It says what a client
with NO witness set up is answered when ONLY the count of a call asks for one:

- `ask`: a soft confirmation that says how many. After a yes, the call runs on the key alone (at most 32
  entities, whatever the witness cap).
- `refuse`: `witness_unavailable`, in words that say how many would do.
- It concerns nothing else. A client that has a witness still needs the press. A label, a witness-tier
  service, the witness scope or a missing clamp never take a spoken yes.
- A yes is the CLIENT's answer. So it stops a misheard sentence and a television, not a stolen key
  (`docs/RUNBOOK.md`).

**`routines[].length`: a routine for a length of time.** With it a person can say how long: "turn off the
fountain for six hours".

- ABSENT, the default: the routine takes none, and a request that names one is `length_not_allowed`.
- `min` and `max` (required) are the shortest and the longest time, in whole minutes. They hold for every caller,
  and `haso-mcp reach` prints them, so the longest is what a stolen key could ask for.
- `say` (required) is said after a run WITH a length, in the place of the routine's own `say`. `{until}` in it is
  the end on the house's clock ("two o'clock in the afternoon"), `{length}` the length ("six hours").
- `phrases` (optional) are sentences that name the routine and hold a length where they have `{length}` (section
  3.1).
- A length is always optional for the caller. The script gets it as the variable `minutes`, a whole number, and
  with none it gets no variable at all: `{{ minutes | default(0) | int(0) }}` in the script tells the two apart.
  Reading the number and ending the time are the script's own work: the server starts it and keeps no timer.
- The limits, the phrases and the `say` count through `serial`. The minutes of ONE run are part of its policy
  hash, so a yes to six hours opens nothing else.

**What the parser refuses.** The parser refuses a file that would load and then silently protect or bound
nothing.

- A clamp's `entity`, a routine's `ask`, `weather` or `agent_scenes` with nothing after it (YAML's null). Read
  as left out, the clamp would count for every entity, the routine would run without its question, and the
  tools would be gone without a word. Leave the whole key out instead.
- Never, clamp and routine ids are 1 to 64 characters of `A-Z a-z 0-9 . _ + -`. A never id may not start
  with `builtin.`.
- A routine's `about`, and its `ask`, are each ONE line of 1 to 100 characters. Each character is a letter,
  mark, number, punctuation mark, symbol or space of any width, in any script (Unicode's general categories
  L, M, N, P, S and Zs). Anything else is refused:
  - a line break, or a line or paragraph separator. A YAML block scalar such as `>` keeps a line break at its
    end: write the line plain or quoted;
  - a tab or other control character;
  - a format character: a zero-width space or joiner, a soft hyphen, a direction mark;
  - a private-use, surrogate or unassigned code point.
- A routine's `ask` also holds a letter or a digit. A client puts it to a person, and spaces or punctuation
  alone say nothing: a client may turn such a round away, and the routine could then never run.
- More than 42 routines is a load error: every one is named to a model. So are more than 4 with a `length`.
- So is an `agent_scenes` whose `max_scenes` is not a whole number from 1 to 40, or that holds any other key.
- Each of a routine's `phrases` is one line by the same rule, of 1 to 60 characters, holding a letter or a
  digit. A routine has at most 8.
- No two routines may share a name. The id said as words, or a phrase, of one may not be the id or a phrase
  of another, once compared as `handle_utterance` compares a sentence with it (section 3.1). One sentence
  would name both. So `good_night` beside a `goodnight` is refused, and so is a phrase "Good night!" of a
  second routine. Within one routine a repeat is only redundant.
- A phrase of a `length` counts as a name too. Two routines may not have `length` phrases that one sentence
  fits: the same words around `{length}`, or "for {length}" beside "for the {length}", which both take "for the
  next hour". No phrase of one routine may be a sentence that a `length` phrase of another would take: "turn off
  the fountain for an hour" beside "turn off the fountain for {length}". Nor may a routine's own plain phrase be
  one that its `length` would take, as it would run without the length it says. A polite word before or behind
  such a plain phrase changes nothing.
- A routine's `length` has `min` and `max`, whole numbers with 1 <= `min` <= `max` <= 10080 (a week). It has at
  most 8 `phrases`, each one line by the rule above with `{length}` in it exactly once and a letter or a digit
  beside it. Its `say` holds `{until}` or `{length}`, or neither, and no other word in braces. Braces in a plain
  phrase or in the routine's own `say` are plain text.
- `{until}` needs a way to say a time: `spoken` not switched off, and a time zone written under `spoken` or
  `weather`. Without one the file is refused.
- In `never[]`, `domain`, `platform`, `label` and every device class are lower-case `a-z 0-9 _`, as Home
  Assistant writes them.
- A clamp's `action` is `set_brightness`, `set_temperature`, `set_volume`, `set_position` or
  `set_color_temp`. Any other word is refused, naming these.
- A clamp's bounds lie within 0..100 (percent), -30..120 (temperature) or 1000..10000 (kelvin).
- There is at most one clamp per action and entity. A clamp pinned to one entity wins over the general one.
- A routine's script has domain `script`, an audited scene domain `scene`. No NEVER domain stands under
  `holds`.
- An unknown key is an error, and no error repeats a value.

**The BUILT-IN NEVER list** cannot be shortened by any file. It holds:

- locks, alarm panels, cameras, device trackers, persons, sirens, valves, buttons, automations, updates;
- covers with device class `garage`, `door` or `gate`, AND covers with no device class at all;
- anything labelled `critical_power`. A label counts when it is on the entity, on its device, or on the
  parent of that device (a relay whose channels Home Assistant lists as child devices). On an AREA it does
  nothing, and `haso-mcp lint` warns of it there; so it does of a `never` entry that fits nothing.

What is said of a SWITCH holds for the light, cover or fan that Home Assistant SHOWS it AS (its platform
`switch_as_x`) as well, because that is a second entity and the only one of the two a client can move. So a
label on the switch counts for the light, and so does a `never` entry that names the switch's `platform`, with
or without its unique id. An entry for a whole kind (`domain: switch`) says nothing about such a light.
Where that switch is a GROUP of switches, the same holds for each member and for a group among them. The light
is still ONE thing: it is counted once and called as itself. If the member list cannot be read, the light is
answered like a target that is not there.

A device class comes from a state attribute or an owner override, and can be missing. So an unclassified
cover fails closed. Give every blind a device class in Home Assistant ("Show as": blind, shade, curtain).
`haso-mcp lint` lists the covers that lack one.

A door release that an integration exposes as a `light` or a `switch` is known to no built-in rule. Pin it
under `never` by domain, platform and unique id. Give one that is a `light` an area of its own in Home
Assistant too. "Turn off the lights" of a room is ONE request for every light there, and is refused as a whole
when one of them is NEVER, needs a witness that the client has not got, or is out of its scopes.

**Group lights.** A GROUP light (any entity of Home Assistant's own platform `group`) is never one target.

- It is replaced by its members, all the way down, read from its state attribute `entity_id`.
- The MEMBERS are what is counted against the two caps of `limits`, each ONCE. A group named beside its own
  members adds nothing. So a room that resolves to nine bulbs, two groups made of those bulbs and two more
  lamps is thirteen entities, and ELEVEN counted lights.
- Every member is held to scope, labels (`critical_power`, `haso_witness`) and NEVER. Each is called one by
  one and written to the EXECUTION record. The DECISION record keeps the id the caller named.
- What the owner says of the GROUP itself holds for every request that reaches its members through it, by its
  name, its id, its area or a group around it. `critical_power` on it, or a `never` entry that fits it, is
  `refused / never_tier`; `haso_witness` on it asks for the press. Its members, reached in any other way (named
  one by one, by a room the group is not in, by `undo`), are judged by their own labels alone. So label the
  members, or their devices: `haso-mcp lint` names the ones that what is said of the group leaves open.
- A cover group with no device class is not taken for a door: its covers are judged by theirs.
- A CLAMP pinned to a group bounds nothing: pin it to each member. `haso-mcp lint` reports it as a problem.
- A `shared` pin of a group lets the client FIND the group and read it, and opens none of its members: each is
  held to the client's scopes by itself. `haso-mcp lint` names the members its key alone does not reach.
- `haso-mcp reach` gives a group no line, because each member has its own.
- A group whose member list cannot be read in full is answered like a target that is not there, and nothing
  is sent. That is a group that is unavailable, or that lists an entity the mirror does not hold.

What the server CANNOT see into is an integration's own room or zone light: a lighting bridge's "zone", for
one.

- That is still ONE target. Home Assistant acts on all its members, whatever their area, labels or NEVER pins.
- It counts as one entity.
- Label a wide one `haso_witness`, pin it under `never`, or leave it without an area (then `areas: all` never
  covers it). While it stands in a room, the first two hold up every request for that whole room, as above.
- `haso-mcp reach` lists it like any light.

Nor can the server see what a routine's script does: NEVER, labels, clamps and caps are not applied to what it
touches. Read each script before you list it, and never set `key_alone: true` for one that opens, unlocks or
disarms anything. Of an audited scene it sees what the scene lists, and judges that as follows.

**An audited scene** is reviewed once and edited afterwards, in Home Assistant's scene editor. So its entry is
a review of what KIND of thing it sets, and what it sets is read again for every run, in the engine and in the
lowest layer.

- `holds` names the domains of the entities the scene may set. Left out, or empty, it is `[light]`. A scene
  that also opens a blind is written `holds: [light, cover]`.
- What it sets is its state attribute `entity_id`, where Home Assistant lists the members of its own scenes. A
  group among them stands for its members.
- One member of another domain, or one member on the NEVER list, and the scene is not run. So too for a light that
  shows a GROUP of switches with one in it that the NEVER list names by its label or its platform: such a light is
  refused by itself as well. A NEVER domain (`NEVER_SERVICE_DOMAINS`) under `holds` is refused when the file loads.
- So too for a member that was left out of the house because its registry row cannot be read: nobody knows
  whether it is labelled `critical_power`. `haso-mcp lint` names each thing that is left out.
- One member that wears `haso_witness`, or stands behind a group or a shown switch in the scene, and the scene
  needs the press, as that member does by itself. A client with no button gets `witness_unavailable`.
- Another LIGHT in the scene is not a change: the review was of a scene of lights.
- The answer is `miss / no_match`, with words of its own: "That scene has changed since the owner looked it
  over...". It is given only for a scene within the client's reach. On the fast path it is the silent miss.
- A scene of platform `homeassistant` that lists nothing is refused too. A scene of an integration (a lighting
  bridge) that lists nothing runs as reviewed: the server cannot see what it sets.
- `haso-mcp lint` names the scene and the members its entry does not cover, and exits 1.

**The frozen service table.** Independently of policy, the actuation path can only emit the nineteen (domain,
service) pairs of `HouseService`.

- None of them belongs to a NEVER service domain (`NEVER_SERVICE_DOMAINS` in `domain/policy.py`):
  `homeassistant`, `hassio`, `backup`, `shell_command`, `rest_command`, `python_script`, `update`,
  `automation`, `lock`, `alarm_control_panel`, `button`, `siren`, `valve`, `camera`, `device_tracker`, and
  `zha`, `matter`, `zwave_js` and `mqtt`, which pair devices or publish arbitrary messages.
- Each pair takes only the data keys listed for it:
  - `brightness_pct`, `color_temp_kelvin` and `rgb_color` for `light.turn_on`: each light only what it takes,
    and never a colour and a colour temperature in one call;
  - `volume_level`, `is_volume_muted`, `temperature`, `hvac_mode`, `position`;
  - `minutes` for `script.turn_on`, a whole number from 1 to 10080. It reaches Home Assistant as
    `service_data: {"variables": {"minutes": 360}}`, as at the top level Home Assistant refuses it. Tried by
    hand against a running Home Assistant 2026.12.2 with made-up lamps; UNVERIFIED in a house.
- `entity_id`, `area_id`, `device_id`, `label_id` and `floor_id` are never accepted as data, because Home
  Assistant would read them as a wider target.
- Scripts and scenes are checked a second time, in the lowest layer, against the routines and audited scenes
  of this file.

**A complete file.**

```yaml
serial: 7
never:
  - {id: elm.door_release, domain: light, platform: intercom, unique_id: elm-door-release}
clamps:
  - {id: elm.heating, action: set_temperature, min: 16, max: 21, stated_max: 23}
  - {id: elm.volume, action: set_volume, min: 0, max: 40, stated_max: 60}
  - {id: elm.white, action: set_color_temp, min: 2200, max: 6500}
routines:
  - id: goodnight
    about: lights out in every room and the heating turned down
    phrases: [time for bed, "we're off to bed"]
    script: {domain: script, platform: script, unique_id: elm-goodnight}
    say: "Good night."
    key_alone: true
  - id: welcome_home
    script: {domain: script, platform: script, unique_id: elm-welcome-home}
    say: "Welcome home."
  - id: restart_home_assistant
    ask: "Restart Home Assistant? The house will be offline for a minute or two."
    script: {domain: script, platform: script, unique_id: elm-restart-home-assistant}
    say: "Restarting Home Assistant."
  - id: fountain_off
    about: the garden fountain off for the minutes given, or with none until the morning
    phrases: [turn off the fountain]
    length:
      min: 15
      max: 1440
      phrases: ["turn off the fountain for {length}"]
      say: "The fountain is off until {until}."
    script: {domain: script, platform: script, unique_id: elm-fountain-off}
    say: "The fountain is off until the morning."
    key_alone: true
audited_scenes:
  - {domain: scene, platform: homeassistant, unique_id: elm-kitchen-cooking}
  - {domain: scene, platform: homeassistant, unique_id: elm-lounge-movie}
soft_confirm: {when_no_wake_word: true, when_media_playing: true}
challenge_ttl_s: 45
limits: {key_alone_max_entities: 6, witness_max_entities: 12, many_without_witness: ask}
weather:
  entity: {domain: weather, platform: met, unique_id: elm-home}
  timezone: Europe/London
location:
  decimals: 2
  place: "Elmford, Westshire"
colors: {key_alone: true}
agent_scenes: {max_scenes: 20}
spoken: {language: en-GB, timezone: Europe/London}
```

This is `tests/fixtures/elm_policy.yaml`. A meta-test keeps it equal to the Elm Cottage test double.

**Reviewing what a key can do alone.** `haso-mcp reach` generates `key_alone_reach`: every (client, entity,
service) a key can use with NO witness. Key-alone routines are included, and each numeric service comes with
the clamp that bounds it. A routine that takes a length of time comes with its limits (`[15..1440 min]`).

- `set_light` is asked about part by part. A light whose colour temperature a key reaches alone has a
  `light.turn_on` line with that clamp (`[2200..6500]`). One whose colour it reaches has a line
  `[any colour]`. A dimmer, or a light that only switches, has neither.
- A key-alone routine is house-wide: EVERY voice client with `house:act` reaches it, whatever its area, unless
  its own `routines` leaves it out (section 7). The list shows that line for each that does. The exception is
  a script labelled `haso_witness`: it needs the button although the routine says `key_alone: true`, and the
  list has no line for it.
- A key-alone routine with its own question (`ask`) has the same line as any other. The client answers the
  question itself, so a stolen key can say yes to it. A client's `confirm` takes no line away either, for the
  same reason.
- The list is what a key can MOVE. It does not show what the key may read, the household tools or the scenes
  it can save, and a routine's line does not say what its script does. Reviewing it with the `scopes` of each
  entry beside it is the acceptance test for the tier model. It is also the first page of the "a node was
  stolen" runbook (`docs/RUNBOOK.md`).
- Its summary (on standard error) says, for each client, how many of those entities ONE request may touch:
  the caps as that client meets them. For a client with no witness set up, it also says whether more is
  asked about (and how much a yes opens) or refused. For a client with `confirm` or `routines` it says those.
- The list for Elm Cottage, produced with the real policy engine, is checked in as a golden file. A test
  fails on any difference.

## 9. The audit record (`domain/audit.py`)

The audit trail records who did what to the house. Home Assistant sees every action as one user, so
attribution lives here. This section is for operators and for anyone who reads the trail with a tool.

- The audit log is append-only JSON lines, one object per event.
- It is the file `audit.jsonl` of `data_dir` (section 10), written by `src/haso_house/audit.py`.
- Unset fields and empty lists are omitted.
- A reader must ignore keys it does not know.

| Field | Type | Present for |
|---|---|---|
| `at` | RFC 3339 UTC | always |
| `kind` | `tool_call` \| `decision` \| `execution` \| `challenge` \| `announcement` \| `auth` \| `config` \| `scene` | always |
| `event` | string | a closed set of words refining `kind` (table below) |
| `count` | integer | how many identical events one record stands for (coalesced `auth` records and coalesced admission refusals) |
| `request_id`, `client_id`, `client_kind`, `session_id`, `tool` | string | whatever is known |
| `target_client_id` | string | the node an announcement is for (`announcement`) |
| `mount` | `voice` \| `operator` \| `household` | the mount a request was refused on (`auth`). A refusal on a path outside the mounts leaves no record |
| `status`, `reason` | envelope status, reason code | `tool_call`; `reason` also on refusals |
| `duration_ms` | integer | `tool_call`: how long the call took, in whole milliseconds, a witness long-poll included. `haso-mcp insights` reads its p50 and p95 per tool from it |
| `decision_id`, `outcome`, `tier`, `policy_hash` | string | `decision`, `execution` |
| `undo_of` | string | the `decision_id` an `undo` reverses, on its `decision` and its `execution`; both are otherwise ordinary records |
| `dry_run` | boolean | `true` on the `decision` and the `tool_call` of a dry run, which no `execution` ever follows; absent otherwise |
| `replayed` | boolean | `true` on the `tool_call` of a call that was answered with a result already given (`detail.replayed: true`, section 3); absent otherwise. A call answered from the answer memory leaves this record and no other |
| `entity_ids` | string[] | targets (`decision`), entities that changed (`execution`), or the text helper an announcement was read from (`announcement / queued`) |
| `entity_count` | integer | `decision`: how many entities were held against the caps of `limits` (section 8): a group is its members, each once, so it can differ from the length of `entity_ids`, which are the targets as ASKED for. Absent when nothing was put to policy. `scene`: how many lights the scene holds |
| `scene_id` | string | `scene`, and the `decision` of an agent scene's run: the scene's id (section 13), never its name |
| `confirm` | `routines` \| `always` | the `decision` on something the key alone may do that the client's `confirm` (section 7) has asked about first: when it is asked, and when the yes let it run. Also the `challenge / minted` of such a question, and the `challenge / consumed` of its yes: `haso-mcp insights` counts those, because a decision that wants a question may find that nobody can be asked (`challenge_mint_limited`) |
| `routine` | string | the `decision` that refused, as `out_of_scope`, a routine policy.yaml declares and the client's own list leaves out (section 7): the routine's id. An id nobody declared is never recorded. A client left no routine at all leaves the same record, although it is answered `Unknown tool` |
| `for_minutes` | integer | the `decision` and the `execution` of a routine's run with a length of time: how long, in whole minutes. On a `decision` that refused the length too |
| `failed_ids` | string[] | `execution` |
| `services` | string[] | dotted names from the frozen table: on an `execution`, and on a `decision` that was approved or that asked for a confirmation (a challenge nobody confirms leaves no other record of whether a cover was to open or to close). A refused `decision` has none |
| `serial` | integer | `config`, `decision` |
| `challenge_id` | string | `challenge`, the `decision` taken after the confirmation, and the `execution` after a spoken yes |
| `evidence_kind`, `evidence_entity` | string | `challenge / consumed` after a press, and the `execution` it unlocked. To follow a press from challenge to execution, go through the `decision_id` of the decision |
| `item_id` | string | `announcement` |
| `priority` | `normal` \| `high` | `announcement / queued`: as clients.yaml rates the helper |
| `tainted`, `wake_word` | boolean | the SERVER's view of the session (what its taint ledger answered), or on `announcement / queued` whether the item is tainted; the client's wake-word claim |
| `text`, `text_digest` | string | what a person said (an utterance, on the `run_routine` record too when it named a routine, the words of a `notes_append`, the query of a `notes_search`, the id of a `notes_read`, `<list name>: <item>` of a `todo_add` or `todo_done`, several items parted by `; `, the list's name of a `todo_list`; never anything of a `send_to_phone`) or, for `weather`, the `when` that was asked for, and its SHA-256, on the `tool_call` record |

| `kind` | `event` | Written by |
|---|---|---|
| `tool_call` | - | the call guard, at the end of every call it admitted or refused. Not for a call of a tool the key's scopes do not open, which is answered "unknown tool" before the guard (log event `tool.call.denied`). Not for a successful `node_hello` or outbox read (30-second polls). Repeated refusals that admission itself gives (`rate_limited`, `client_suspended`, `scope_missing`) are coalesced into one record a minute per client, bucket and reason, with `count`; the first is written at once. A call the client abandoned has no `tool_call` record: a `decision` and an `execution` without one is how a hang-up looks. So does a call that crashed after it ran, a bug, which logs `tool.call.crashed`. |
| `decision` | - | the actuation use case, BEFORE anything runs |
| `execution` | - | the executor itself, inside the run it shields from cancellation, so the record exists even when the client has hung up |
| `challenge` | `minted`, `consumed`, `declined` (reason `confirmation_declined`), `refused` (with `reason`: a ledger refusal, `client_suspended` or `policy_changed`) | the actuation use case; `save_scene` for its own question (after which there is no `decision` and no `execution`, only the `scene` record); and the household mount's writes for a client with `confirm: always`, whose `tool_call` is the only other record. A challenge that silently expires or is superseded leaves no audit record (it is a log event); its later retry is `refused`. |
| `announcement` | `queued`, `acked` | `queued`: the announcement pull, once per listing node, with `target_client_id`, `entity_ids` (the helper), `item_id`, `priority` and `tainted`, and NO `client_id`, `request_id` or `tool`, because no client asked. `acked`: the node's `outbox_ack` |
| `auth` | `missing_key`, `unknown_key`, `expired_key`, `suspended`, `wrong_mount` | the gate, for every 401 and 403 about a key (never for a request it refused for its headers, `Host` or size); at most one record per mount, event and recognised client a minute, with `count` and `mount`; `client_id` is set whenever the key was recognised |
| `config` | `clients_loaded`, `policy_loaded` | the composition root of `serve` only, at start-up and on every reload, with `serial`. The evaluating commands (`lint`, `reach`, `policy-explain`) write no audit record of any kind |
| `scene` | `saved`, `replaced`, `deleted` | `saved` and `replaced`: `save_scene`, once the scenes file holds it, with `client_id`, `tool`, `scene_id`, the lights' ids as `entity_ids` and their number as `entity_count`. `deleted`: `haso-mcp scenes delete`, with `scene_id` and `entity_count` and no `client_id`: whoever ran the command as the server's user. A run of a scene leaves the ordinary records of the actuation path, its `decision` naming the scene by `scene_id` |

An `execution` record, for example:

```json
{"at": "2026-03-02T08:00:03+00:00", "kind": "execution", "request_id": "r-41", "client_id": "kitchen-node",
 "tool": "act", "decision_id": "d-17", "tier": "witness", "policy_hash": "9c1f…",
 "entity_ids": ["cover.lounge_blind"], "services": ["cover.open_cover"],
 "evidence_kind": "entity_edge", "evidence_entity": "binary_sensor.kitchen_confirm_button"}
```

**Never recorded:**

- a key, a key hash, a token;
- state attributes;
- announcement text;
- the `answer` of an `outbox_ack`;
- anything of a `send_to_phone`: its words, title, destination and link, the person and the phone;
- the name of an agent scene. A sentence that named one keeps neither its `text` nor its `text_digest`,
  also when the scene was not run: the house was away, or it is another room's;
- the room and the words of a `say_in_room`. Its `tool_call` record has neither `text` nor `text_digest`.

A line holds the fields of the table above and nothing else, whatever the code hands over: the log has an
allow-list of its own. It also drops `text` and `text_digest` from announcement, auth and config records,
and from the acknowledgement and the outbox read.

**Retention of what a person said.** `text` is stored when the call was handled or refused: `ok`, `partial`,
`refused` and `needs_confirmation`. For a `miss` (the words went on to a language model), only `text_digest`
is kept. So too for a SENTENCE answered `unavailable` (`handle_utterance`, and the `run_routine` it becomes
when it names a routine): while Home Assistant is down that is the answer to ANY sentence, and a node lets it
fall through to its model like a miss (section 4). Any other tool keeps the `text` of a call answered
`unavailable`: a note or a list item that could not be saved stands nowhere else. How long:

- As long as the rest of the record, unless `audit_text_days` (section 10) is set. Then the server takes
  `text` and `text_digest` out of every record older than that many days: at its start, and once a day.
- At once for one client: `haso-mcp forget-words ID [ID ...]`, offline, as the service's user. Exit 0, and it
  says from how many records; 1 when no record of those clients holds words; 2 when the trail cannot be
  rewritten, or when root runs it in a `data_dir` that is another user's. What the client says from then on
  is kept again.
- Both leave everything else of the record: who did what, when, and how it ended. This is the only way a
  line changes once it is written, and no tool can ask for it.
- Both rewrite the trail, its rotated files and every copy beside them named `audit.<digits>.jsonl` (a date). A
  copy under any other name, or elsewhere (a backup), keeps its words.

**Who reads it.**

- On the machine: the files are the service user's alone (mode 0600). So it is that user and root. They are
  also who can run `haso-mcp insights`, which reads the files directly and asks for no key.
- Over the network: only an operator key that holds `operator:transcripts` (section 3.2). `audit_tail` hands
  every other operator key the record with `text_digest` and `"text_withheld": true` in place of `text`.
- The digest is a plain SHA-256. It joins records, and whoever GUESSES a sentence can check the guess against
  it. So it is a correlation handle, not a secret.
- The server itself reads the newest 5,000 records when it starts and then every 600 s, to order
  `house://vocabulary` (section 4). Of an `execution` record it reads only `client_id`, `entity_ids` and
  `undo_of`. What one client did orders that client's list only.

**Lines this build cannot read.** An unknown key is ignored. A word this build does not know (a tool or a
reason of a newer build, after a rollback) leaves its field unset, and the rest of the record is read. A line
that is torn or damaged, or whose `kind` or `status` is unknown, is skipped: it stays in the file, and
`haso-mcp insights` counts it.

**Fail closed.**

- The `decision` record is written BEFORE an action runs. If it cannot be written, the call is answered
  `unavailable / audit_unavailable` and nothing runs.
- One exception, where nothing would run anyway: a lost DECISION record of a first-round fast-path
  `out_of_scope` is answered with the silent miss. `audit_unavailable` would tell "not yours" from "not
  there".
- Records written after the fact that fail are logged and counted, and the result stands.

**Bounded.** The log rotates at `audit_max_mb` and keeps `audit_keep_files` old files.

- So this server alone cannot fill the disk its own fail-closed rule depends on. Together with the coalescing
  above, a stolen key cannot switch the house's voice control off by flooding the log.
- The same bound is how far back the trail reaches. One voice key running flat out at its default limits
  writes about 64 KB a minute. So the default 300 MB is some 3.4 days of it.
- Size `audit_keep_files` for the history you want. 50 MB times 101 files, about 5 GB, is about 8 weeks of
  that worst case. Or lower `act_per_minute` and `read_per_minute` for a node that needs less.
- Every rotation that deletes a file logs `audit.history.dropped`, with the age of the newest record lost.

## 10. Server settings (`haso_mcp/config/`)

The server's own settings: where Home Assistant is, where the files are, how to log. Operators set them once.
They are validated once, at start-up.

- Environment variables use the prefix `HASO_MCP_`. They override the settings file.
- The settings file is optional, and named on the command line: `haso-mcp --config FILE COMMAND`.

| Key | Default | Meaning |
|---|---|---|
| `mode` | required | `standalone` or `supervisor` |
| `ha_url` | required in `standalone` | the Home Assistant WebSocket URL; `ws://` to another machine (any host but the name `localhost` or a literal loopback address) is refused unless `ha_allow_cleartext` is set |
| `ha_allow_cleartext` | `false` | accept a `ws://` link to another machine, on a network you trust: the token then crosses it unencrypted, and the server still warns at every start |
| `ha_token_file` | required in `standalone` | a FILE holding the long-lived token (a systemd credential); the token is never a setting. A non-admin Home Assistant user is enough for everything except the operator tool `system_log` |
| `bind_host`, `bind_port` | `127.0.0.1`, `8765` | any host that is not loopback is refused, by design |
| `allowed_hosts` | `["127.0.0.1:*", "localhost:*"]` | `Host` values the gate accepts |
| `max_body_bytes` | `65536` | the gate's body cap |
| `policy_file`, `clients_file` | required | paths of policy.yaml and clients.yaml. `init` alone does without them and without `data_dir` (section 14) |
| `data_dir` | required | where `audit.jsonl` and `outbox.jsonl` live, beside the empty advisory lock `.audit.jsonl.lock` (safe to delete while the server is stopped), `client_keys.json` and its lock (section 7), and with `agent_scenes` in policy.yaml `agent_scenes.json` and its lock (section 13). Needs a filesystem with `flock`: Linux and macOS are supported |
| `audit_max_mb`, `audit_keep_files` | `50`, `5` | the audit log rotates at this size and keeps this many old files |
| `audit_text_days` | unset | after how many days what people said (`text`, `text_digest`) is taken out of the audit log, whose records stay (section 9). Unset: it stays as long as its record |
| `clients_reload_s` | `5` | how often clients.yaml is checked for changes (also reloaded on SIGHUP) |
| `persona_file`, `quirks_file` | optional | the text of the two owner-written resources |
| `household_file` | optional | the path of household.yaml (section 12). Unset: there is no `/household/mcp` at all |
| `log_format`, `log_level` | `json`, `info` | see `docs/TELEMETRY.md` section 6 |
| `otlp_endpoint` | unset | export traces when set (needs the `otlp` extra) |

**Ranges and forms.**

- `bind_host` is a LITERAL loopback IP. `localhost` is refused.
- `max_body_bytes`: 1..1048576.
- `clients_reload_s`: in (0, 300].
- `audit_max_mb`: 1..1024. `audit_keep_files`: 0..100. `audit_text_days`: 1..3650.
- `log_format` is `json` or `console`. `log_level` is `debug`, `info`, `warning` or `error`.
- `ha_url` is `ws://` or `wss://`, and `otlp_endpoint` is `http://` or `https://`. Each has a host and no user,
  password, query or fragment.

**Environment and file.**

- In the environment, `allowed_hosts` is a comma-separated list.
- An empty `HASO_MCP_*` variable counts as unset. An unknown one is ignored.
- An unknown key in the settings FILE is an error, and so is a mapping key written twice.

**The credential** is the file's content, or `SUPERVISOR_TOKEN`.

- It is exactly one token of printable characters, at most 4096 bytes.
- A credential file that others can read, write or execute is refused at start-up. Group access is allowed,
  because a systemd credential is granted through an ACL.

**No cleartext token across the network.** With `ws://` to a host other than this machine, the long-lived
token would be sent unencrypted on every connect. So the settings are REFUSED at start-up.

- "This machine" is the name `localhost` exactly (in any case of letters), or a literal loopback address. A
  longer name such as `localhost.elm-cottage.example` is another machine.
- Use `wss://`. `docs/RUNBOOK.md` section 8 says how to give a Home Assistant on the home network a
  certificate without touching what else talks to it.
- Or run both on one machine.
- Or set `ha_allow_cleartext: true` on a network you trust. The server then starts, and logs the warning
  `ha.link.cleartext` every time.

In `supervisor` mode the URL is the Supervisor's Core proxy, and the credential is the Supervisor token from
the environment. Neither is configurable.

## 11. Which failures are HTTP, which are JSON-RPC errors, which are envelopes

A client sees three kinds of failure: an HTTP status, a JSON-RPC error, or an ordinary envelope. This table
says which is which, so a client author knows where to look.

| Failure | Wire |
|---|---|
| no key, an unknown key, an expired key, a client whose entry was deleted | **HTTP 401**, `WWW-Authenticate: Bearer`, no envelope |
| a key of another kind than the mount serves, a SUSPENDED client, a request carrying `CF-Connecting-IP`, `Cf-Ray` or `X-Forwarded-For`, or one with an `Origin` header (no page in a browser can be a client; with a valid key the audit trail shows it as `wrong_mount`) | **HTTP 403** |
| too many requests WITHOUT a valid key from this address (the gate's back-off; a valid key is never delayed). After 5 answers of 401 the address waits 1 second, and each further one doubles the wait, up to 300 seconds; 300 quiet seconds forget it. Not a setting | **HTTP 429** with `Retry-After` |
| any method but POST on a mount | **HTTP 405** with `Allow: POST` |
| a `Host` outside `allowed_hosts` / a body over `max_body_bytes` | **HTTP 421** / **413** |
| a tool the key's scopes do not open, or that does not exist | JSON-RPC `-32602` "Unknown tool" (HTTP 400) |
| an invalid or expired `requestState` (section 5) | JSON-RPC `-32602` "Invalid or expired requestState" |
| an unknown resource, and EVERY refused resource read (section 4) | JSON-RPC `-32602` "Unknown resource" |
| a crash inside the server | in a tool: a result with `isError: true`, a fixed text and no structured content; in a resource read: JSON-RPC `-32603` |
| EVERYTHING else: refusals, misses, the house being down, bad arguments, rate limits, failed confirmations | an ordinary tool result holding a ToolEnvelope, `isError: false` (section 1) |

**What a client sees.**

- The gate's refusals come ahead of all MCP parsing, so they are bare HTTP statuses.
- An SDK client sees every HTTP status of 400 or more that has no JSON-RPC body as one generic error. A client
  that wants to tell them apart has to look at the HTTP status itself.
- The 403 for a wrong-kind key and for a suspended client rests on the SDK turning away a token that lacks the
  mount's scope. If an SDK release changes that, those two cases are answered 401. So a client should treat
  401 and 403 alike.

## 12. `household.yaml` (`haso_house/household/config.py`)

household.yaml switches on the household mount (section 3.3): calendars, notes, mail ingest, to-do lists,
phones and speech in other rooms. Owners edit it. It is named by the `household_file` setting, and read once,
at start-up.

- Each of the six sections is optional, and switches its source on. `mail` needs `notes`.
- A file that holds nothing but comments switches nothing on: the mount is there, with no tool in it. One with
  nothing in it at all is refused: that is a copy that failed.
- `reads_taint` says what a read costs the conversation.

**The server does not start when:**

- an unknown key is present, or a mapping key is written twice;
- `mail.rejected_folder` or the mailbox log-in is not ASCII;
- the notes directory does not exist, or the server's user cannot write it;
- a credentials file is readable by group or others;
- two of `phones.people` share a name, ignoring case;
- a `phones.people[].notify` is not a Companion app phone's action, `mobile_app_<device>`.

A calendar reference that does not resolve to exactly one `calendar` entity, or a to-do reference that does
not resolve to exactly one `todo` entity, is NOT served. It is an error of `haso-mcp lint`. A speech script
reference that does not resolve to exactly one `script` entity is one too: `say_in_room` is still listed, and
answers `unavailable / house_unavailable` until the reference resolves. So is a `phones.people[].notify` that
Home Assistant has no action for: `send_to_phone` answers that person's notes in the same way.

**Before enabling this mount on a real house:** in `standalone` mode the server's Home Assistant token must
belong to a dedicated NON-admin user. This mount hands third-party text to a language model. The token behind
it should not be able to administer the house.

| Key | Default | Meaning |
|---|---|---|
| `calendar.calendars` | required, 1..8 | rename-proof references `{domain, platform, unique_id}` of the ONLY calendars `agenda` reads |
| `calendar.timezone` | `UTC` | an IANA zone; "today" is a whole day of it |
| `notes.directory` | required | the Markdown folder. Every `.md` file in it and below it is served, as untrusted text, except hidden files and folders. When the directory ITSELF can be written by its group or by others, the server warns once at start-up (`household.notes.shared_directory`). It does not check the files or the folders below it |
| `mail.host`, `mail.port` | required, `993` | the IMAPS server of ONE dedicated mailbox. TLS verification cannot be switched off |
| `mail.credentials_file` | required | a mode-600 file: the username on line one, the password on line two. Never logged |
| `mail.authserv_id` | required | the authserv-id the RECEIVING provider writes into `Authentication-Results`. Only safe when that provider stamps this header on EVERY delivered message and removes incoming ones that carry its id (RFC 8601 section 5); check a delivered message before enabling. Never the id of an upstream relay: nothing would stop a sender from forging that header |
| `mail.allowed_senders` | required, 1..32 | the household's own addresses |
| `mail.rejected_folder` | `Rejected` | where rejected mail is moved. It must exist, and nothing checks that: while a message cannot be filed there, no later mail is stored. A name with a space is written as it is |
| `mail.poll_s` | `300` | 30..86400; a failed poll is retried with a doubling delay, one hour at most |
| `todo.lists` | required, 1..8 | the ONLY to-do lists the to-do tools reach: `{entity: {domain: todo, platform, unique_id}, name}`. `entity` is a rename-proof reference whose domain must be `todo`. `name` is the owner's short word for the list, the only thing a caller picks a list by: 1..32 characters of `a-z`, `0-9`, space, `_` and `-`, starting with a letter or digit, and no two lists share one. Without the `todo` key the three tools are NOT LISTED and answer as any unknown tool |
| `todo.default` | the first list | the `name` a call that gives no `list` is about; it must be one of the listed names |
| `phones.people` | required, 1..8 | the ONLY people `send_to_phone` sends to, `{name, notify, maps}` each, in the order its description names them. Without the `phones` key the tool is NOT LISTED and answers as any unknown tool |
| `phones.people[].name` | required | 1..40 characters, ONE printable line: the word a caller picks the person by, whole and ignoring case, and the name the answer says ("Sent to Alice's phone."). No two people share one, ignoring case |
| `phones.people[].notify` | required | the phone's notify action without `notify.`: the Companion app's `mobile_app_<device>`, as Home Assistant lists it under Settings -> Tools, Actions. `mobile_app_` and then 1..53 characters of `a-z`, `0-9` and `_`, so 64 at most. Any other action is an error: `notify` itself would reach every phone, and another notifier is not a phone. Nothing checks it before a note is sent: one that is not there answers `unavailable / house_unavailable` |
| `phones.people[].maps` | `apple` | `apple` or `google`: which maps app the link of a note with a destination opens (section 3.3) |
| `reads_taint` | `true` | whether a household read that succeeds taints the session that made it, which ends house control and the five household writes in that conversation (section 3.3). `false` leaves the session as the read found it; a session tainted otherwise is refused as before. A YAML boolean and nothing else: `no` and `false` are the same, `"no"` or `0` is an error |
| `speech.script` | required | the rename-proof reference `{domain: script, platform, unique_id}` of the ONE Home Assistant script `say_in_room` starts; its domain must be `script`. The owner writes it, with the two fields `room` and `message`, and it decides which speaker, which voice and how loud. Without the `speech` key the tool is NOT LISTED and answers as any unknown tool |
| `speech.rooms` | required, 1..12 | `[{name}]`: the ONLY rooms a sentence can be said in, and what the tool's description names. `name` is 1..40 characters of one printable line, at most one space at a time, and no two rooms share one, ignoring case. The script is handed the name as written here |
| `speech.never_say` | none | up to 20 lines that `say_in_room` never has said, in no room: write every wake word of the house here. Each is 1..40 characters of one printable line with at least three letters or digits. Without it every line is said |

**Mail ingest** is a background service, not a tool. It never sends mail, never follows a link and never acts
on what a message says.

**When a message is ACCEPTED.** All of these must hold:

- It is at most 256 KB. A message whose size the mailbox does not state counts as larger.
- Its one From address is on `allowed_senders`.
- The FIRST (topmost) `Authentication-Results` header carries `mail.authserv_id` and `dmarc=pass`, with
  `header.from` equal to the From address's own domain.

How that header is read:

- AS WRITTEN, never decoded. An RFC 2047 encoded-word the provider copied from the envelope address stays the
  inert text it is.
- A header further down is ignored: a sender can forge those.
- One that holds a quoted string ANYWHERE is a rejection, unread: a sender can put `; dmarc=pass ...` inside a
  quoted envelope address, which a provider would copy there. A provider that quotes a harmless value (a
  signature's `header.b="ab/cdEF"`) is refused for it too, on the days it does.
- A pass for another domain is a rejection.
- Only the first `dmarc=` result in that header counts.
- A bare From match is never enough.

**Rejected mail** is moved to `rejected_folder` and counted by reason: `too_large`, `sender_not_listed`,
`not_authenticated`, `unreadable`. Nothing of it is stored.

- A message that makes the parser fail, or that causes an unexpected error, is `unreadable` too, and so is one
  with no text in it (a photo alone, for one). No message can stop the server.
- When the notes folder cannot take a message, nothing is rejected: the poll fails, the message stays unseen
  and is tried again.
- Nor may one stall it. A `From` or `Content-*` header longer than 2 KB, in the message or in any body part,
  is `unreadable` before anything is parsed. The standard library's parsers take quadratic time on those. A
  real one is a tenth of that, and headers nobody parses may be of any length.
- No body part is parsed until the sender is believed.

**Volume.**

- At most 50 messages are handled per poll.
- At most 2,000 stored messages are kept under `mail/`. Past that, the poll fails with `NotesError`, the
  message stays unseen in the mailbox, and ingest resumes once old files are deleted.
- Nothing is ever evicted.

**What is kept of an accepted message.**

- Only the `text/plain` body. An HTML-only body, or one whose `text/plain` part is blank, has its tags
  stripped. Nothing is rendered or fetched.
  Attachments are ignored.
- The body is cut to 8,000 characters.
- It is written as a NEW note `mail/<date>-<hash>.md`. The subject is never part of a path.
- The note starts with front matter: `source: email`, `trusted: false`, `from`, `date`, a one-line `subject`.
- It holds the body as DATA, inside a fenced block.

**The date.** `<date>` and `date` are the message's own `Date` header, zone and all.

- That holds when it has a zone, and lies between 1970 and one day after the ingest.
- A date that is missing, that the parser cannot read (whatever it raises), or that lies outside that range
  is replaced by the time of ingest.
- A date never makes an accepted message `unreadable`. It never names a note by a year nobody lived in:
  `mail/` is scanned newest first BY NAME.

From then on it is a note like any other: found by `notes_search`, read by `notes_read`, untrusted, and
tainting.

```yaml
# Elm Cottage: examples/household.yaml
reads_taint: true
calendar:
  timezone: Europe/London
  calendars:
    - {domain: calendar, platform: caldav, unique_id: elm-family}
notes:
  directory: /var/lib/haso-mcp/notes
mail:
  host: imap.mailhost.example
  credentials_file: /etc/haso-mcp/mailbox-login
  authserv_id: mx.mailhost.example
  allowed_senders: [alice@elm-cottage.example, ben@elm-cottage.example]
todo:
  default: shopping
  lists:
    - {name: shopping, entity: {domain: todo, platform: shopping_list, unique_id: elm-shopping}}
    - {name: jobs, entity: {domain: todo, platform: local_todo, unique_id: elm-jobs}}
phones:
  people:
    - {name: Alice, notify: mobile_app_alice_phone}
    - {name: Ben, notify: mobile_app_ben_phone, maps: google}
speech:
  script: {domain: script, platform: script, unique_id: elm-speak-in-room}
  rooms: [{name: Kitchen}, {name: Snug}]
```

## 13. Agent scenes: the file, and the commands that list and delete them (`haso_house/scene_store.py`)

Agent scenes (`save_scene` and `run_scene`, section 3.1) live in one file that this server keeps. This section
is for owners and operators: the file, and the commands that list and delete scenes.

**The file.**

- ONE file of `data_dir`, `agent_scenes.json`, mode 0600.
- Beside it: its advisory lock `.agent_scenes.json.lock` and, for the instant it is written,
  `.agent_scenes.json.tmp`.
- Scenes are no part of Home Assistant's configuration, and Home Assistant never sees one. A run sends
  `light.turn_on` and `light.turn_off`, light by light.

**How it is written.** The file is written WHOLE every time:

1. a temporary file is flushed to the disk;
2. it is renamed over the old one;
3. the directory is flushed.

So a power cut leaves the old file or the new one.

- `serve` and `haso-mcp scenes delete` take turns through the lock. Each reads the file again under it before
  it writes.
- A file that cannot be read in full (damaged, or edited into what is no scenes file) is used by nobody. The
  server keeps the scenes it had in force, and refuses to save (`store_unavailable`) rather than write back
  less than it read. The commands exit 2.

**How it is read.** The server reads the file when it starts, and then whenever it changed, every 5 seconds.
So a scene deleted from the command line can no longer be named or run within 5 seconds. The voice mount's
listening nodes are told to list their tools again (section 4).

```json
{"format": 1, "scenes": [{"id": "sc-6Qm2", "name": "date night", "area": "lounge",
  "saved_at": "2026-03-02T19:00:00+00:00", "saved_by": "lounge-node",
  "lights": [{"entity": {"domain": "light", "platform": "hue", "unique_id": "elm-lounge-lamp"},
              "on": true, "brightness": 30.0, "color": "#ff8c00"},
             {"entity": {"domain": "light", "platform": "hue", "unique_id": "elm-lounge-ceiling"},
              "on": false}]}]}
```

| Field | Rule |
|---|---|
| `format` | `1`. A file of another format is refused, never guessed at |
| `id` | opaque, 1 to 64 of `A-Z a-z 0-9 _ -`, never first a `-`; minted at the first save, kept when the scene is replaced, and what `scenes delete` takes |
| `name` | what the scene is called: ONE printable line of 1 to 40 characters with a letter. No two scenes share one, once compared as a sentence is compared with a routine's name (section 3.1) |
| `area` | the id of the area whose lights it holds, as it stood when the scene was saved |
| `saved_at`, `saved_by` | when it was saved, RFC 3339 with a UTC offset, and the client whose node saved it |
| `lights` | 1 to 32 lights, each once, by rename-proof reference (`entity`): `on`, and for a lit one any of `brightness` (percent), `color_temp` (kelvin) and `color` (`#rrggbb`) |

**The commands** are offline. They open the file of `data_dir` and ask Home Assistant nothing, so they work
while the server is stopped.

- Like `insights`, they run as the service's user (the file is that user's alone) and take no key.
  `docs/RUNBOOK.md` section 13 says how.
- Whoever can run them can read every scene's name and delete any scene. That is how a house's own dashboard
  lists and deletes them, with no language model in between.

| Command | Standard output | Exit |
|---|---|---|
| `haso-mcp scenes list` | one line per scene: its id, name, area, how many lights, when and by which client it was saved | 0; 2 when the file cannot be read |
| `haso-mcp scenes list --json` | `{"scenes": [{"id", "name", "area", "lights", "saved_at", "saved_by"}]}`, `lights` being how many, in the file's order; `{"scenes": []}` with no file | as above |
| `haso-mcp scenes delete ID` | `deleted ID` | 0; 1 when no scene has that id; 2 when the file cannot be read or written, or when root runs it in a `data_dir` that is another user's (the error names that user) |

**A deletion is audited** as a `scene / deleted` record in the server's audit trail (section 9).

- The command writes it, with the scene's id and how many lights it held.
- It writes into a trail it rotates as `serve` does, at the server's own `audit_max_mb` and
  `audit_keep_files` (section 10).
- A record the command cannot write is said on standard error, and the deletion stands.

## 14. `haso-mcp init`: drafts of the three files (`haso_mcp/app/init_command.py`)

`haso-mcp init --out DIR [--room AREA] [--json]` reads the house once and writes a first `policy.yaml`,
`clients.yaml` and `household.yaml` for its owner to go on from. This section is for owners, and for a program that
sets a house up.

**What it needs, and touches.** Of the settings (section 10) only those that say where Home Assistant is: `mode`,
and in `standalone` mode `ha_url` and `ha_token_file`. It opens no policy_file, clients_file or household_file,
writes nothing to `data_dir`, leaves no audit record and sends Home Assistant no service call.

**The room.** `--room` takes an area's name, alias or id. An id wins over a name, also over the name another area
has by now: Home Assistant keeps the id of an area that is renamed. A name that two areas share is refused, with
their ids, also when only one of them has lights. Without `--room` it is the area with the most lights, the first by
id of equals. A light that its owner hid, or that its device calls a setting or a diagnostic (`entity_category`), does
not count there: it may be a status light.

**What the drafts say.**

| File | Switched on | Switched off, as comments |
|---|---|---|
| `clients.yaml` | ONE voice client, `<area>-node`: scopes `house:act`, `house:read`, `node:self`; `key_alone: {areas: [<area>], domains: [light]}`; no witness | the scenes that set only lights the key reaches, under `key_alone.shared` |
| `policy.yaml` | under `never`, every "light" of the WHOLE house that may be something else (below), with those that stand in no room | every script as a routine (at most 40), every scene under `audited_scenes` (at most 40), and `limits` for a room of more than 6 lights (below) |
| `household.yaml` | nothing | every calendar and every to-do list (at most 40 of each) |

- `keys: []` stands in `clients.yaml` once, as the last line of the entry, indented by four spaces: nobody can call
  the server until `keys:` and, below it, a `sha256` line of `keygen` take its place. `keygen` prints that line
  indented by two spaces, which is too few here; the note above `keys: []` shows how far in it goes.
- `never` is written as `[ ... ]` with a comma behind each entry, so that any of them can be deleted, the last one too.
- Where a file has no room for all of a kind, the ones that look safe come first.
- A `#` hard against a key, or against the indentation of a list, switches a line off. Deleting that `#` alone
  switches it on. A note has a space behind its `#`.
- Each candidate has its entity id, its name, and whether it looks safe, and why. In doubt it is not safe:
  - a script never is, because this server cannot see what it does;
  - a scene is when Home Assistant itself keeps it and lists under `entity_id` only lights the key reaches.
    Otherwise the draft names the worst that it sets besides: a lock or another way in first, a light last;
  - a calendar or a list is when Home Assistant itself keeps it (`local_calendar`, `local_todo`,
    `shopping_list`), because then nobody outside writes in it. That says nothing of who may HEAR it: whoever can
    speak to a client with the scope can. The draft says both, and does not call one safe.

**A light that may be something else.** Some door releases, relays and plugs are a `light` to Home Assistant. One
whose `supported_color_modes` does not say that it dims is kept out when its id, name or alias has an English word
for a way in, an alarm or an appliance, or when its device is also a lock, a camera, an alarm panel, a siren, a
valve, a door or a gate. The word may be in the plural, have a number behind it or be joined to another (`Gate2`,
`DoorRelease`, `frontdoor`). Of a light that SHOWS a switch ("Show as light"), the names and the device of that switch
count as its own, and of a group of switches those of each member. The channels of one relay are one device. That the
ROOM is called a garage or a gate excuses nothing. A light that stands for others (`entity_id`) is kept out too, unless
each is a lamp of its room. A light in no room is judged alike, so that giving it a room later does not bring it into
reach. A light that is not known to dim and that nothing speaks against is reached; its line in `clients.yaml` and the
report say to look at it.

One thing `init` cannot see: a bridge's own room or zone light whose members Home Assistant does not list. It is ONE
light to this server and moves all it stands for, in other rooms too (section 8, "Group lights"). `clients.yaml` says
to look for one.

**The room as a whole.** The key is proven light by light. "Turn off the lights" is ONE request for every light that
Home Assistant has in the room (section 8), and can be refused while each lamp by itself works. `init` looks for the
two causes, and the drafts and `next` say each with its way out:

- Another light stands in the room: one that is kept out, one labelled `critical_power` or `haso_witness`, or a group
  that lists no members, or one that the key does not reach. An area of its own in Home Assistant takes it out of
  the way, and it stays out of reach. The line under `never` is to be deleted only for a lamp.
- The room has more lights than one request may touch on the key alone (section 8, `limits`): more than 6 are asked
  about first, more than 12 are refused. `policy.yaml` then holds the `limits` line for that number, switched off. For
  more than 32 there is no such line, because no policy lets a key alone switch more at once.

A light to keep out whose unique id or platform `policy.yaml` cannot hold (an empty one, say) stops `init`, with the
light's entity id: the label `critical_power` in Home Assistant refuses it to every client instead.

**Names are untrusted.** Whoever can rename a thing in Home Assistant wrote its name, a room's included. A name can
keep a light out; it never lets one in and never makes a candidate safe. It is shown behind an entity's or an area's
id only, in double quotes, as one line of at most 40 characters: the digits 0 to 9, spaces, `-_'&+/` and the letters
of the Latin, Greek, Cyrillic, Armenian, Georgian, Han, Japanese, Korean, Thai, Devanagari, Bengali and Tamil scripts
(a wide or a joined form as its plain one). Anything else is a `?`. An id is a double-quoted YAML value in which every
character but printable ASCII is escaped.

**What it promises.**

- A DIR that exists, an empty one or a dangling link included, is refused before the house is asked anything.
- The drafts are written to a hidden directory beside DIR, mode 0700, and loaded from there by the server's own
  wiring. DIR gets its name only when all three load, `lint` finds no error, and the reach (as `haso-mcp reach`
  lists it) is exactly the lights of the room. Otherwise nothing is left behind, unless the process is killed: then a
  `.haso-mcp-init-*` directory may stay beside DIR, and can be deleted.

Exit 0, or 2 with nothing on standard output and the reason as the LAST line on standard error, which begins with
`haso-mcp: `. The server's own log goes to standard error too, a JSON object a line, so other lines may stand above it.
What a terminal's encoding cannot write is a `?` in the report.

**`--json`** prints one object, in ASCII. Every name in it is as shown above, never as Home Assistant has it.

| Key | Value |
|---|---|
| `directory`, `files` | the absolute path of DIR; the names of the three files |
| `client` | the id of the drafted client |
| `room` | `{"id", "name", "lights"}`, `lights` being how many the key reaches |
| `rooms` | the same for every room `--room` would take, the one that would be chosen first |
| `reach` | the lines `haso-mcp reach` prints for the drafts |
| `only_switch` | the entity ids of the lights the key reaches that are not known to dim: a person should see that each is a lamp |
| `not_meant` | `[{"entity_id", "name", "why"}]`, the lights the key reaches that its owner hid, or that a device calls a setting or a diagnostic. Neither keeps the key from it |
| `kept_out` | the same of what stands under `never` |
| `in_the_way` | the entity ids of the lights that stand in the room and that the key does not reach. While there is one, every request for the whole room is refused |
| `candidates` | `[{"kind", "entity_id", "name", "safe", "why"}]`, `kind` being `routine`, `scene`, `calendar` or `todo_list`. All of them, also those a file had no room for. Of a calendar or a list `safe` says only that nobody outside writes in it |
| `lint` | the lines `haso-mcp lint` prints for the drafts |
| `next` | what is left for a person to do, a sentence each |
