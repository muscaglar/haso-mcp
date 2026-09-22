# Changelog

A change to a public contract (a tool schema, a configuration key, the audit record, a log event name or
a metric name) is marked **contract**.

## 0.1.0 (unreleased)

The first version, so everything is new and nothing is marked.

- **contract** (BREAKING, while the contract is alpha) Announcements are PULLED, and the announce hook is
  gone. A voice client lists up to four text helpers under the new clients.yaml key `announce_from`
  (`{entity: {domain: input_text, platform, unique_id}, priority?: normal|high, tainted?: true}`); when a
  listed helper changes to a new, non-empty text, the server queues it for every client that lists it. It
  only reads: nothing is written back, and what a helper held at start-up or across a reconnect is never
  spoken. `tainted` defaults to `true`. REMOVED with no replacement shim: `POST /hooks/announce` (now 404),
  the `hooks` mount, the client kind `automation` (a clients.yaml that still has one is refused, naming
  `announce_from`), the scope `hooks:announce`, the reason code `outbox_full`, the span `hook.announce`, and
  `examples/home-assistant/rest_command.yaml`. RENAMED: the limit `hooks_per_minute` is `announce_per_minute`
  (per listing client), the rate bucket `hooks` is `announce`. NEW: the log events `announce.pulled` and
  `announce.dropped`, the counter `haso_announcements_pulled_total`, the audit field `priority`; an
  `announcement / queued` record now names the helper in `entity_ids` and no `client_id`. What a node uses
  (`node_hello`, the outbox resource and its item, the cue, `outbox_ack`) is unchanged. This closes the item
  that was open below: a Home Assistant on another machine can now make the house speak, and the server
  still listens on loopback only. UNVERIFIED against a real Home Assistant (the in-memory one only).
  `docs/CONTRACTS.md` section 6, `docs/RUNBOOK.md` section 9.
- `ha_url` over `ws://` to another machine is now REFUSED at start-up, where it used to be a warning: the
  token would cross the network unencrypted on every connect. `ha_allow_cleartext: true` accepts that on a
  network you trust, and the server then still warns (`ha.link.cleartext`). `docs/RUNBOOK.md` section 8 says
  how to give a Home Assistant on the home network a certificate without touching what else talks to it.
- Local and in person is the project's security posture, not a limit of this version: the server binds to
  the loopback address only and refuses any other, and README and `docs/ARCHITECTURE.md` section 11 list a
  LAN listener, TLS termination, remote access, a cloud relay and a companion app as NOT planned.
- Contract version 1, fixed in `docs/CONTRACTS.md`: the `ToolEnvelope`, the turn claims in request `_meta`,
  the tools and resources of `/voice/mcp` and `/operator/mcp`, the confirmation rounds, announcements,
  the schemas of `clients.yaml` and `policy.yaml`, the audit record and the settings.
- The three tiers (KEY_ALONE, WITNESS, NEVER) decided on resolved entities; soft and entity-edge witness
  confirmation; the NEVER list enforced in the policy engine and again in the lowest layer, which can emit
  only a frozen table of (domain, service) pairs.
- Per-client keys with scopes, stored as hashes; revocation within seconds; rate limits and a mint cap.
- The fast path (`handle_utterance`): recognise without executing, then policy.
- The announcement outbox, the JSONL audit log with rotation, and the telemetry catalogue of
  `docs/TELEMETRY.md`: structured logs, spans and Prometheus metrics.
- The commands `serve`, `keygen`, `lint`, `reach` and `policy-explain`; `standalone` and `supervisor` modes.
- The key-alone reach list of the example house is checked in as
  `tests/integration_core/golden/key_alone_reach.txt`; a difference fails a test and is reviewed line by line.

- **contract** (additive) `clients.yaml`: in `key_alone` and `witness_scope`, `areas` also takes the word
  `all` (every area the house has; never an entity with no area) and the new optional `domains: [...]`
  narrows a scope to those entity types; `shared` pins, `labels` and key-alone routines are not narrowed
  (`script` is refused as a domain: scripts run only as routines), and every other rule applies on top,
  unchanged. Files without them load as before. `haso-mcp lint` warns of `areas: all` with no `domains`;
  `keys.loaded` gains the integer field `all_area_clients`; the policy hash format is 2.

- **contract** (additive) The household mount, `/household/mcp`, served only when the new optional setting
  `household_file` names a household.yaml (`docs/CONTRACTS.md` sections 3.3 and 12,
  `examples/household.yaml`): the tools `agenda`, `notes_search`, `notes_read` and `notes_append`; the scopes
  `household:read` and `household:write` for voice keys; the clients.yaml limit
  `household_write_per_minute` (6). Every result is `"untrusted": true`, and a successful read taints the
  caller's session in the server's mirror (new taint cause `household_read`), so house actuation is refused
  for the rest of that session. A background mail ingest stores authenticated mail from listed senders as
  untrusted notes. New log events `household.*`, the span `household.mail.poll`, the metrics
  `haso_household_mail_total` and `haso_household_mail_poll_failures_total`, and the config source
  `household_file`. `haso-mcp lint` reports a listed calendar that does not resolve, and `agenda` answers
  `unavailable` rather than an empty day when none does. No message can stop the mail ingest: one that
  breaks the parser is rejected as `unreadable`; `household.mail.poll_failed` names the cause in
  `error_type`. UNVERIFIED against a real calendar and a real mailbox.

- **contract** Polish from the first run against a real Home Assistant. A link the server stops says so
  with the new `info` event `ha.link.closed`, its last line wherever the stop landed (connected, connecting
  or waiting to retry); it is no longer `ha.link.down` with cause `shutdown` at `warning`, so a clean run of
  `lint`, `reach` or `serve` no longer ENDS in a warning (every other cause is unchanged). In `standalone`
  mode the link asks Home Assistant once whose token it holds (`auth/current_user`) and logs the new
  `warning` event `ha.credential.admin` (booleans `is_admin`, `is_owner`, each read by itself; never a name,
  an id or the token) when that user is an administrator or the owner; an ordinary user, a refusal or an
  unknown command log nothing. UNVERIFIED against a real Home Assistant: the reply's shape has only met the
  scripted one. In `supervisor` mode the new `info` event `ha.credential.supervisor` says once that the
  token is admin-equivalent by nature. `haso-mcp lint` always ends with one summary line on standard output (it printed nothing when everything
  resolved); `haso-mcp reach` adds one summary line per client on standard error, its standard output
  unchanged. `make check` runs exactly what CI runs.

- **contract** (additive) Dry run and undo (`docs/CONTRACTS.md` section 3). `act`, `run_routine` and
  `handle_utterance` take an optional boolean `dry_run`: the call is admitted, charged, resolved, decided
  and audited, and then nothing runs, no challenge is opened and nothing is cached; the answer has the
  status a real call would have had, no `say`, and `detail.dry_run`, `detail.services`,
  `detail.would_change` and, where a confirmation would be asked, `detail.would_need` (behind the witness
  button `would_change` holds only the ids the caller named itself, and `detail.count` says how many). A dry
  run reads the session-taint mirror and never writes it, so a replay of any length leaves the live sessions
  alone. The new tool `undo`
  (scope `house:act`, argument `idempotency_key` only) puts back what the caller's last executed action
  changed, within five minutes and one level deep, as an ordinary action under the same policy; the same
  `undo` key replays for 60 seconds and is `nothing_to_undo` after that, never a second run; new reason
  codes `nothing_to_undo` and `not_undoable`. The audit record gains `dry_run` (on the `decision` and the
  `tool_call` of a dry run) and `undo_of`; the log events `policy.decision` and `tool.call.finished` gain
  the field `dry_run`, and `haso_policy_decisions_total` the label `dry_run` (dashboards that sum over all
  labels are unaffected). The new log event `undo.remembered` says what the undo memory made of each run,
  which is why a later `undo` is refused. What can be undone is one table,
  `src/haso_house/usecases/undo.py`.

- **contract** (additive) `haso-mcp insights [--since 7d] [--json]`: a read-only, offline report from the
  audit log files in `data_dir` (Home Assistant is never asked): requests per client and tool with their
  ok, refused and miss counts, refusals by reason, fast-path misses per sentence with the most frequent
  first (a miss keeps only its digest, so the words show only where the log holds them), what asked for a
  witness, how often the button was pressed and how long people took, real actions against dry runs and
  undos, and p50 and p95 of each tool's duration; `--json` prints the same report as JSON. For the last
  of these the `tool_call` audit record gains the integer `duration_ms` (older records have none and are
  left out), and a line whose `at` carries no offset is no longer read as a record. The header names the
  first record read, and a read that finds none says on standard error which file it looked in, so a log
  that starts late or a wrong `data_dir` does not read like a quiet week. `docs/RUNBOOK.md` section 7 says
  how to read the report once a week.
- `examples/home-assistant/`: an automation that announces "The washing is done" outside quiet hours (by
  writing a text helper since announcements are pulled: the first entry above), the labels that change
  what voice can do, and how to point an MCP client at `/operator/mcp`. A test holds them to the example
  clients and the operator mount's tools. UNVERIFIED against a real Home Assistant: the YAML file has only
  been parsed, never loaded by one.

- **contract** Hardening and observability after an audit of the whole tree.
  - The gate takes its mounts from the `Mount` enum, as the ASGI composition does. `/household/mcp` was
    missing from a hand-written list, so its 401 and 403 answers were neither backed off, logged
    (`auth.failed`), counted nor audited, and its requests were counted under `mount="none"`. The `mount`
    of an `auth` audit record can therefore be `household` (`docs/CONTRACTS.md` section 9 now says so).
  - New log events: `http.request.rejected` (warning; `mount`, `http_status`) for every 4xx the application
    answers that is no authentication failure (the SDK's 400, 405 and 406, a 404; the announce hook's own
    400, 404 and 429 too), and `tool.call.abandoned` (info) for a call cancelled before its answer: the
    caller hung up, or the server is stopping. An abandoned call still has no `tool_call` audit record.
  - The log event `hook.announce` is removed; the span of that name stays. A hook call is logged as
    `tool.call.finished` with `tool: hook_announce`, and a 403 as `auth.failed`: that line does not name
    the client, the AUTH audit record does, as on the MCP mounts.
  - `tool.call.crashed` and `server.service.crashed` gain the token field `where`: `module:function:line`
    of the innermost frame of this project's own code, never a message or a value.
  - The context key `challenge_id` is also bound around `witness.evidence.accepted` and an
    `outside_window` rejection, and `tool` around `confirmation.state.rejected`, so a press joins its
    challenge and a forged state names the tool it was aimed at.
  - The `service` log field, span attribute and metric label are spelled as the audit record and
    `services` spell it, `light.turn_on`; they were `light_turn_on`.
  - A refused `Origin` or `Host` header is no longer quoted in a warning of the MCP SDK's own logger: the
    gate and the auth journal already report both in fixed words.
  - The Home Assistant token file is refused when others can read, write or execute it (`chmod 600` it);
    group access stays, because a systemd credential is granted through an ACL.
  - The settings file and household.yaml refuse a mapping key written twice, as clients.yaml and
    policy.yaml always did: the last `allowed_senders:` no longer wins silently. `mail.rejected_folder` and
    the mailbox log-in must be ASCII, and a value imaplib cannot encode is a failed poll
    (`household.mail.poll_failed`, `error_type` `UnicodeEncodeError`), no longer the end of the server.
  - `notes_search` scans the folder's own notes first and `mail/` newest first, and says
    `"truncated": true` in `detail` (on a miss too) and on `household.notes.searched` when a scan cap cut
    it short. Notes calls run on a thread of their own and answer `history_unavailable` after 5 seconds,
    so a hung notes folder cannot starve the audit writer. `agenda` reads the listed calendars together,
    under one 6 second limit instead of one per calendar.
  - SIGTERM and Ctrl-C end the process by returning, not by the signal being raised again after uvicorn's
    shutdown, so `finally` blocks and the last trace export run.
  - The setting `log_content` is removed before release: it had no effect, and what a person said is
    never logged (it is in the audit log). The unused `hardware` test marker is gone. `mcp` is capped
    below its next major (`docs/ENGINEERING.md` section 9).

- **contract** Fixes after an adversarial review of the household mount, mail ingest, undo and wide scopes.
  - Mail: the `Authentication-Results` header is judged as written, never decoded, so an encoded-word
    copied from the envelope address cannot decode into a `dmarc=pass` clause. A `From` or `Content-*`
    header over 2 KB, anywhere in a message, is `unreadable` before anything is parsed (the standard
    library takes quadratic time on those), and no body part is parsed until the sender is believed.
    At most 2,000 stored messages are kept under `mail/`; past that the poll fails with `NotesError`
    and the message stays unseen.
  - A Home Assistant group (platform `group`) is judged, counted, called and audited as its members,
    all the way down; one whose members cannot all be read is answered as not there. Calls now go to
    the members, `haso-mcp reach` gives a group no line, and an integration's own room or zone light
    is still one target (`docs/CONTRACTS.md` section 8).
  - Notes are opened from the folder down with no symlink followed at any step, so a file or directory
    swapped for a symlink after the id was checked is refused, as is anything that is not a regular file.
  - Of two undos in flight under two keys, one runs and the other is answered `nothing_to_undo`.
  - The `summary` of an `agenda` event is one PRINTABLE line: control and invisible characters are dropped.
  - New log event `audit.history.dropped` (warning, new number field `age_s`) each time rotation deletes
    an audit file; the documents state how long the default 300 MB lasts under one key running flat out.

- **contract** Least privilege for the read-only operator key: this NARROWS what `operator:read` returns.
  What people said to the house, dictated into `notes_append` or searched their notes for (the `text` of a
  `tool_call` audit record) is personal, and house diagnostics do not need it. `audit_tail`, the one
  operator tool that serves audit records, now hands a key with `operator:read` alone each such record
  WITHOUT `text`, with its `text_digest` (records can still be joined) and the new boolean
  `"text_withheld": true`. The new scope `operator:transcripts` brings `text` back exactly as it was served
  before: masked for token-shaped content, cut to 500 characters, marked untrusted. It opens no tool by
  itself, so clients.yaml refuses it without `operator:read`, and on a `voice` or `automation` client;
  `session_id` is masked as before. **To keep the old behaviour** add `operator:transcripts` beside
  `operator:read` on the operator's entry; `examples/clients.yaml` gives the laptop `operator:read` only.
  **Known limit:** `text_digest` is an unsalted SHA-256, so a short or guessable sentence can still be
  confirmed by guessing; the threat model states it as a residual risk (`docs/ARCHITECTURE.md` section 12).
  The log event `operator.read` gains the boolean field `transcripts` (words left the server in this
  result), and a withheld text counts in its `redacted`. `haso-mcp insights` is unchanged: it reads the
  audit files directly, so the machine's file permissions decide who can run it (the service's user and
  root), and its documents now say so.
- **contract** (additive) New log event `household.notes.shared_directory` (warning, no field, never a
  path), once at start-up when the mode of `notes.directory` lets its group or others write: whoever can
  write there can put text in front of the language model. The server starts all the same, and
  `haso-mcp lint` prints the same warning for a person.
- `docs/RUNBOOK.md` section 2 said the words of a turn are on the `decision` record; they are on the
  `tool_call` record of the same `request_id`. Its audit-trail command now selects that kind too, and the
  table has its row.
- `AGENTS.md`: the page to read first when changing the code (commands, the package map with each package's
  test directories, the request flow, what to touch for each common change and which tests pin it, the gates,
  the invariants), routing into the other documents. `tests/meta/test_agents_guide.py` fails when it outgrows
  200 lines, names a path, a test, a heading, a make target, a command, an import contract or a code name
  that does not exist, states a count the code does not have, leaves a directory of `tests/` unmentioned, or
  disagrees with the package directories under `src/`. What differs in the MCP SDK 2.x, the `2026-07-28`
  protocol and `httpx2` from what a reader may remember is now in `docs/ENGINEERING.md` section 9.
  `docs/MAINTAINING.md` no longer says the test directories mirror the modules (they are groupings), and its
  recipe for a new domain names `SCOPE_DOMAINS`.
- **contract** Mail ingest takes a message's `Date` defensively (`docs/CONTRACTS.md` section 12). The note's
  file name and its front matter `date` are the message's own date only when it has a zone and lies between
  1970 and one day after the ingest; a date that is missing, that the standard library cannot parse
  (whatever it raises: an absurd zone offset is an `OverflowError` on some interpreter releases and none on
  others) or that lies outside that range is the time of ingest. Before, such a message from a listed,
  authenticated sender was `unreadable` on one interpreter and accepted on another, and a readable date
  from the year 9999 named a note that the newest-first scan of `mail/` would never have let go of. The file
  name is built without the C library's `strftime`, whose `%Y` differs by platform before the year 1000.
  The tests no longer depend on which bytes make one interpreter's email parser raise: a parser or a store
  that raises `AttributeError`, `OverflowError`, `UnicodeEncodeError` or `RecursionError` is INJECTED, and the
  hostile raw messages are kept as a separate test of what holds on every interpreter (the poll never
  raises, the service keeps running, a stranger's message is never accepted, what is stored is sound).
  UNVERIFIED on Linux and on Python 3.12: run on macOS with Python 3.13, and there also against an email
  parser patched to raise nothing on those messages.

What v0.1 has not been verified against is listed in `README.md` under Status.
