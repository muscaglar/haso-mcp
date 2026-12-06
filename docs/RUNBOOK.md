# Runbook

For the person who operates one haso-mcp server. It says what to do, in order, when something happens;
why the server behaves as it does is in `docs/ARCHITECTURE.md`, and every name quoted here (log events,
metrics, audit fields, settings) is defined in `docs/TELEMETRY.md` and `docs/CONTRACTS.md`. Paths are those
of the systemd install in section 1. Examples use the fictional house Elm Cottage and its `kitchen-node`.

Two things to keep in mind throughout:

- **Logs** are JSON lines on standard error, so under systemd they are in the journal:
  `journalctl -u haso-mcp -o cat | jq -cR 'fromjson? | select(.level == "error")'`.
- **The audit trail** is `audit.jsonl` (and the rotated `audit.1.jsonl`, `audit.2.jsonl`, ...) in `data_dir`.
  It is where attribution lives: Home Assistant sees every action of this server as one user.

## 1. Install as a service (`standalone` mode)

Run once, by hand, on 18 October 2026: on a Raspberry Pi 5 with Raspberry Pi OS Lite (Debian 13), the unit as
shipped, with this layout and these modes (the virtual environment built with uv instead of `python3 -m venv`).
The tests check the unit and these steps as text.

```sh
# The service user: no login, no home directory.
sudo useradd --system --no-create-home --shell /usr/sbin/nologin haso-mcp

# The program, in its own virtual environment (run from a checkout of this repository). The
# dependencies are the exact versions of uv.lock, each checked against its hash.
uv export --frozen --no-dev --no-emit-project --output-file /tmp/haso-mcp-requirements.txt
sudo python3 -m venv /opt/haso-mcp
sudo /opt/haso-mcp/bin/pip install --require-hashes -r /tmp/haso-mcp-requirements.txt
sudo /opt/haso-mcp/bin/pip install --no-deps .

# Configuration: root-owned, readable by the service, writable by root only. Start from the examples.
sudo install -d -m 0750 -o root -g haso-mcp /etc/haso-mcp
sudo install -m 0640 -o root -g haso-mcp examples/policy.yaml examples/clients.yaml /etc/haso-mcp/
sudo install -m 0644 deploy/systemd/haso-mcp.env /etc/haso-mcp/

# The Home Assistant long-lived token: one line, readable by root only. Create it for a dedicated,
# NON-admin Home Assistant user: that is enough for everything except the operator tool system_log.
sudo install -m 0600 -o root -g root /dev/null /etc/haso-mcp/ha_token
sudoedit /etc/haso-mcp/ha_token

sudo install -m 0644 deploy/systemd/haso-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now haso-mcp
# It answers {"status":"ok"}: the process runs. That is liveness only.
curl -s http://127.0.0.1:8765/healthz
```

Then edit `/etc/haso-mcp/haso-mcp.env` (the Home Assistant address), `clients.yaml` and `policy.yaml` for your
house. The example files describe Elm Cottage, and every key hash in them is a placeholder that
authenticates nobody: issue real keys as in section 4.

`supervisor` mode (a Home Assistant app) uses `deploy/addon/config.yaml`; read the comments at its top
first: the server listens on loopback only, and no container image ships with it.

### Running a command with the service's settings

`lint`, `reach` and `policy-explain` need the same settings and the same token as the service. Never run them
as root against `/var/lib/haso-mcp`: one root-owned file there and the server can no longer write its audit
log, which switches actuation off (section 3). This shell function runs a command as the service user, with
the credential loaded the way the unit loads it and a throw-away data directory. `--wait` hands back the
command's own exit status, so `haso ... lint && ...` stops on a finding; `--pipe` lets the output be piped:

```sh
haso() {
  sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp -p PrivateTmp=yes \
    -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
    -p LoadCredential=ha_token:/etc/haso-mcp/ha_token \
    /bin/sh -c 'export HASO_MCP_MODE=standalone HASO_MCP_DATA_DIR=/tmp \
                HASO_MCP_HA_TOKEN_FILE="$CREDENTIALS_DIRECTORY/ha_token"; exec env "$@"' sh "$@"
}
# lint: exit 1 when a reference does not resolve, 2 when the files or Home Assistant cannot be read.
# A warning (a cover with no device class) never changes the exit code.
haso /opt/haso-mcp/bin/haso-mcp lint
# reach: everything each key can do with NO witness.
haso /opt/haso-mcp/bin/haso-mcp reach
```

**After every edit of `clients.yaml` or `policy.yaml`:** raise `serial`, run `lint`, run `reach` and read its
output line by line. That list is exactly what a stolen key can do on its own, so reviewing it is the
acceptance test of your configuration. `clients.yaml` is picked up within 5 seconds (`clients_reload_s`) or at
once with `sudo systemctl reload haso-mcp`; `policy.yaml` needs `sudo systemctl restart haso-mcp` in v0.1.
A restart reads BOTH files, so it needs no reload after it. (A reload that arrives while the server is still
starting ends that start, and the unit starts it again 5 seconds later.)

### Choosing how many entities one request may touch

"Turn off the lounge lights", said to the lounge speaker, is ONE request for every light of the lounge. With
the defaults a key alone may touch 6 entities in one request and a witnessed one 12
(`limits.key_alone_max_entities`, `limits.witness_max_entities` in `policy.yaml`). A room with more lights
than the first number asks for more than the key:

- A speaker that HAS a confirm button asks for the press ("Press the confirm button to turn off 11 things in
  the Lounge.").
- A speaker with NO button set up ASKS, because only the number stands in the way and you are at home:
  "That's 11 things at once. Shall I go ahead?", and a yes runs it (`limits.many_without_witness: ask`, the
  default). With `many_without_witness: refuse` it answers instead "That's 11 things at once. From here I
  can do up to 6 at a time."
- What needs a button for ANOTHER reason is never opened by a yes, in either setting: a light labelled
  `haso_witness`, a cover, the vacuum, a heating mode, another room. Such a speaker says "That one always
  needs a confirm button, and none is set up for this speaker.": pin a button under `witness` in
  `clients.yaml`, or take the label off.

If the question itself is one too many for a room you switch every evening, raise the number:

1. Run `haso /opt/haso-mcp/bin/haso-mcp reach` and, for the speaker of your largest room, count the `light.turn_off` lines of that
   room. That is the number to fit. A Home Assistant GROUP light has no line and costs nothing: a group is
   counted as its members, each once, however many groups hold the same bulbs. (An integration's own room
   or zone light is one line and one entity.)
2. Write it, with a witness cap at least as large, raise `serial`, and restart:
   `limits: {key_alone_max_entities: 16, witness_max_entities: 16}`. The bounds are 1 to 32 and up to 64;
   raising the first above 12 without writing the second is refused, so that the witness cap is a choice too.
3. Run `reach` again: its summary now says, per client, `at most 16 in one request (16 with a witness)`,
   and for a speaker with no button `at most 6 in one request; more is asked about, up to 12 after a yes
   (no witness is set up)` or `...; more is refused (no witness is set up)`.
   For a client you trust less, lower it there: `key_alone: {max_entities: 4}` in `clients.yaml`. A client can
   only lower the policy's number; a higher one is refused when the file loads.

What a larger number means if that speaker's key is stolen: nothing new is within reach. The key reaches the
same lights, the same reversible services and the same clamped numbers as the `reach` list says, in fewer
requests: a thief turns a room dark with one sentence instead of three. What it changes is how fast, not
what, so choose it for the room, and keep the LIST short instead. The same holds for `ask`: the yes is
the speaker's own answer, so a stolen key can give it. It stops a sentence that was misheard and a
television that said "everything off"; it does not stop a thief, who with `ask` switches up to
`witness_max_entities` of the same lights at once (never more than 32). `witness_max_entities` is the
limit that holds against a stolen key of such a speaker, and `many_without_witness: refuse` makes
`key_alone_max_entities` hold as well. A request that may run for longer also
holds its answer for longer when devices are dead: 10 seconds for every four entities
(`docs/CONTRACTS.md` section 5, "Request timeout").

## 2. A node was stolen

A key alone is deliberately worth little: its own room plus a small named set, six entities at a time
(or the number you chose above),
reversible services, numbers inside your clamps (a light's white among them), a light's colour if your
policy.yaml says `colors: {key_alone: true}`, and the routines you marked `key_alone: true` (any voice
key runs those, whatever its room). Anything wider needed a press of the confirm button, which the server
observes through Home Assistant and a key cannot fake. Revoke first, investigate afterwards.

If that client's `key_alone` said `areas: all`, "its own room" was the whole house (every area, or every
entity of its `domains`), still only so many at a time and still never a NEVER entity. Do not work that out from the
file: step 2 prints the list, and it is the FIRST thing to read once the key is revoked. A Home Assistant
GROUP light is not in it: the server judges, counts, calls and audits a group as its members, and each
member has its own line. An integration's own room or zone light IS in it, as one line and one target,
and Home Assistant acts on all its members, whatever their area, labels or NEVER pins
(`docs/CONTRACTS.md` section 8 says how to keep a wide one out of reach).

**1. Delete the client's entry from `clients.yaml`.** Keep a copy of the file as it was; step 2 needs it.

```sh
sudo cp -p /etc/haso-mcp/clients.yaml /etc/haso-mcp/clients.before.yaml
# Delete the whole entry that begins with "- id: kitchen-node", and raise serial.
sudoedit /etc/haso-mcp/clients.yaml
# SIGHUP: at once. Without it: within 5 seconds.
sudo systemctl reload haso-mcp
journalctl -u haso-mcp -o cat --since -2min | jq -cR 'fromjson? | select(.event | startswith("keys."))'
```

You must see `keys.loaded` with the new `serial`, and the audit trail gains a `config` / `clients_loaded`
record. Only the running server writes that record: `lint`, `reach` and `policy-explain` leave nothing in
`audit.jsonl`, so every `clients_loaded` there is a real reload. **`keys.load.failed` means the edit did not parse: the PREVIOUS file stays in force and the key still
works.** Fix the file and reload again. From the moment of the reload the key is answered 401, and a
confirmation that node was waiting for can no longer complete. Its later attempts are `auth` /
`unknown_key` audit records with no client id. If you would rather see them attributed, set
`suspended: true` on the entry instead: the key is answered 403, each attempt is an `auth` / `suspended`
record naming the client, and you delete the entry later.

**2. Read what the key could do alone.**

```sh
haso HASO_MCP_CLIENTS_FILE=/etc/haso-mcp/clients.before.yaml /opt/haso-mcp/bin/haso-mcp reach \
  | grep '^kitchen-node '
```

One line per (entity, service), with the clamp that bounds a number and the routine that reaches a script:
`kitchen-node light.kitchen_ceiling light.turn_on key_alone_area`; a light whose white the key could set
alone has a second such line with its clamp, `[2200..6500]`, and one whose colour it could set a third,
`[any colour]`. This is the upper bound of the harm
without a button press. If a line surprises you, the policy was too wide: fix it before step 4. A scope of
`areas: all` prints one line per entity it covers TODAY, in every room; an entity that has no area is not
among them.

**3. Read the audit trail for its client id.**

```sh
sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' | jq -cs 'map(select(.client_id == "kitchen-node"
  and (.kind | IN("tool_call", "decision", "execution", "challenge", "auth")))) | sort_by(.at) | .[]'
```

Start from when the node was last known to be in the right hands, and check FIRST that the trail still
reaches back that far: the `insights` line `the first at ...` (section 7) names the oldest record kept. A
key running flat out wraps the default 300 MB in about three and a half days, and
`audit.history.dropped` in the server's log says when that happened and how old the lost records were.

| `kind` | What it tells you |
|---|---|
| `tool_call` | How each call ended: `tool`, `status`, `reason`. It alone carries the WORDS of the turn (`text`), kept when the call was handled or refused; a miss keeps only `text_digest`. The `request_id` joins it to the records below. |
| `decision` | What was asked for and what policy answered: `outcome`, `tier`, `reason`, `entity_ids`, and `services` unless it was refused (so a confirmation nobody gave still says whether the blind was to open or to close). Written BEFORE anything ran. |
| `execution` | What actually changed (`entity_ids`), what failed (`failed_ids`), which `services`. An execution with `tier: "witness"` names the button that confirmed it (`evidence_entity`): somebody in the house pressed it. |
| `challenge` | Confirmations that were `minted`, `consumed`, `declined` or `refused`. Many `minted` with no `consumed` is a key asking for things it could not confirm. |
| `auth` | Refused requests, coalesced to one record a minute with a `count`: `expired_key`, `suspended`, `wrong_mount` (the key was tried on the operator mount). |

A `decision` and an `execution` with no `tool_call` record is a client that hung up; the action ran anyway.

**Who sees the words.** The command above reads the files as root, so it shows every `text`. Through the
operator tool `audit_tail`, a key with `operator:read` alone gets each such record WITHOUT the words: the
`text_digest` and `"text_withheld": true` (`docs/CONTRACTS.md` section 3.2). That is nearly always enough:
what ran, when, for which key and on which entities is all there, and equal digests are equal sentences.
The digest is no secret, though: it is an unsalted SHA-256, so whoever holds that key can confirm a short
or guessable sentence by hashing guesses, the way section 7 checks a missed one. When the investigation does need the words through the mount (was that sentence spoken, or injected?), add
`operator:transcripts` beside `operator:read` on that operator's entry, raise `serial`, and delete it again
when you are done; both edits take effect within 5 seconds. Every read that carried words is an
`operator.read` log line with `transcripts: true` and the key's `client_id`.

**4. Issue a new key** for the replacement node.

```sh
# Prints the key ONCE, and the sha256 line for clients.yaml.
/opt/haso-mcp/bin/haso-mcp keygen
```

Add the entry again with the new hash (the same `id` is fine: the audit trail then reads as one story),
raise `serial`, run `lint` and `reach`, reload. Give the key to the node over a channel you trust; it is
stored nowhere, so a lost key means another `keygen`. Never put the old hash back. If the confirm button
went missing with the node, remove that device from Home Assistant first: the entry's `witness` pins its
`unique_id`. Delete `clients.before.yaml` when you are done.

## 3. `audit.write.failed` fires

The server writes a `decision` record BEFORE it acts and refuses to act when it cannot. So this event,
with `kind: "decision"`, means **voice control is failing closed**: `act`, `run_routine`, `undo` and
`handle_utterance` answer `unavailable / audit_unavailable` and nothing runs. With another `kind` the
action stood and only its record is missing. Reads keep working either way.

1. Look at the event's `error_type` (a class name, never a message) and at how often it happens:
   `haso_audit_write_failures_total` and `haso_audit_write_duration_seconds` on `/metrics`.
2. `OSError` / `PermissionError`: `sudo ls -la /var/lib/haso-mcp`. Every file must belong to `haso-mcp`
   (mode 0600). A root-owned `audit.jsonl` or `.audit.jsonl.lock` is what a command run as root leaves
   behind: `sudo chown haso-mcp:haso-mcp` it. Then `df -h /var/lib/haso-mcp`: the log rotates at
   `audit_max_mb` and keeps `audit_keep_files` old files (300 MB in all by default), so this server alone
   cannot fill a disk, but something else can.
3. `TimeoutError`: the write was given up after its bounded wait (2 seconds). The disk is slow or hung;
   the record may still land. Look at the machine (an SD card at the end of its life looks like this).
4. Nothing needs restarting: every record opens the file afresh, so the next call succeeds as soon as the
   disk does. Confirm with a `decision` record newer than the failure. The lock file
   `.audit.jsonl.lock` is empty and may be deleted only while the server is stopped.

## 4. A key is about to expire

`keys.expiring` (warning; `key_owner`, `days_left`) is logged after every load of `clients.yaml`, and once a
day, when a client's longest-lived key has 14 days or less; `haso_key_days_until_expiry` is the smallest of those
numbers over all clients, as a gauge (`+Inf` when nothing can expire). The gauge names no client: the
warning's `key_owner` does. An expired key is answered 401 and
leaves `auth` / `expired_key` audit records that name its owner.

Rotate without downtime; a client may hold two keys at once for exactly this:

1. `haso-mcp keygen`, and add the new `sha256` as a SECOND entry under the client's `keys`. Raise `serial`,
   reload, and check for `keys.loaded`.
2. Move the node to the new key and watch it say hello: `node.hello` in the log, with the node's
   `client_id`.
3. Remove the old entry (or give it a `not_after` a few days ahead), raise `serial`, reload.

`not_after` is an ISO 8601 timestamp WITH a UTC offset, such as `"2027-01-01T00:00:00+00:00"`; only an
absent `not_after` means "never expires", and anything else refuses the whole file.

## 5. Giving a cover a device class

The NEVER list refuses garage doors, doors and gates for every client, and it fails closed: a cover with
NO device class is treated as one of them, because a missing attribute must not open a door. Such a blind
is answered `refused / never_tier` even for a client whose scopes include it, and `haso-mcp lint` lists it
as a warning ("treated as NEVER until you give it one").

1. In Home Assistant open the entity's settings and set **Show as** to what it is: blind, shade, curtain,
   awning, shutter or window. (`garage`, `door` and `gate` stay NEVER by design.)
2. No restart: the server mirrors the registry and resyncs by itself within seconds
   (`house.sync.finished`).
3. Check: `lint` no longer lists it, and

   ```sh
   haso /opt/haso-mcp/bin/haso-mcp policy-explain --client kitchen-node \
     --action '{"action": "open", "targets": {"entity_ids": ["cover.lounge_blind"]}}'
   ```

   shows tier `witness` where it showed `never` (name a client whose scopes include the cover, or the
   answer is `out_of_scope`). Covers always need a witness, so they never appear in `reach`.
   `policy-explain` evaluates only and cannot act.

## 6. The household mount: calendar, notes, mail and to-do lists

`/household/mcp` exists only when the `household_file` setting names a household.yaml
(`examples/household.yaml`, `docs/CONTRACTS.md` section 12). **Before enabling it on a real house:** in
`standalone` mode the server's Home Assistant token must belong to a dedicated NON-admin user.

```sh
# household.yaml: root-owned like policy.yaml and clients.yaml. Start from the example.
sudo install -m 0640 -o root -g haso-mcp examples/household.yaml /etc/haso-mcp/
echo 'HASO_MCP_HOUSEHOLD_FILE=/etc/haso-mcp/household.yaml' | sudo tee -a /etc/haso-mcp/haso-mcp.env

# The notes directory: inside the unit's StateDirectory (the only place the service may write),
# and the SERVICE USER's. A plain sudo mkdir leaves it root-owned, and the server refuses to start.
sudo install -d -m 0700 -o haso-mcp -g haso-mcp /var/lib/haso-mcp/notes

# The mailbox log-in (only with a mail section). Unlike ha_token the server reads it itself, so it
# is the service user's, mode 0600: root-owned or 0640, and the server refuses to start.
sudo install -m 0600 -o haso-mcp -g haso-mcp /dev/null /etc/haso-mcp/mailbox-login
# Username on line one, password on line two.
sudoedit /etc/haso-mcp/mailbox-login
```

A calendar is any `calendar` entity Home Assistant already has, so add the calendar integration there
first; `entity_get` on the operator mount shows its `platform` and `unique_id`. `lint` wires the mount
exactly as `serve` does, so a notes directory or a log-in file the server would refuse is exit 2 here,
before the restart. A notes directory that its group or others can WRITE is served all the same, with one
warning from `lint` and one in the log (`household.notes.shared_directory`): whoever can write there can
put text in front of the language model and change what was dictated, so `chmod go-w` it unless the share
is meant. Then give a voice key the scopes `household:read` and `household:write`, run
`haso-mcp lint` (a listed calendar that does not resolve is an error, and is not served), and restart.

**What a stolen voice key can read and write through this mount:** with `household:read`, the start, end
and title of the events of the LISTED calendars (never a description, a location or an attendee), every
`.md` file of the notes directory, stored mail included, 2,000 characters a read, and the open items of
the to-do lists household.yaml names. With `household:write` it can add lines to `voice-inbox.md` and,
where household.yaml has a `todo` key, add items to the listed lists and tick them off, six writes a
minute in all, and nothing else. It cannot read a file outside the notes directory, send mail, write to a
calendar, or delete or rename a to-do item. So keep out of the notes directory and off those lists
whatever a thief must not read, and revoke as in section 2: the mount asks the same clients.yaml. Every
read of a note is a TOOL_CALL audit record whose `text` is the query or the note id:
`sudo jq -c 'select(.tool == "notes_read" or .tool == "notes_search")' /var/lib/haso-mcp/audit.jsonl`.

**"It won't switch the light on after it read the calendar."** That is the default: a household read
taints its conversation, so no house action and no household write follows in it; a new conversation
starts clean. A household that would rather keep the conversation going writes `reads_taint: false`
at the top of household.yaml and restarts. The server then marks nothing after a read, and the tools'
descriptions tell the model that reading does not end house control, so it does not refuse what the server
would do. What that costs: whoever can write into a listed calendar (an invitation will do), a note, the
mailbox or a shared list can then put words in front of a model that may go on to act, within the key's
reach and tiers. A session the node itself marks tainted (it read a web page) or that heard a tainted
announcement is still refused, with or without the setting. The node keeps a rule of its own: a node that
counts these tools as untrusted reads still ends house control after one of them, while the descriptions
tell its model that reading does not. So change the node's configuration in the same step, and the two
agree. If house control still ends after a household read, look at the node's configuration, not this
server's; `taint.raised` says which cause the server saw (`household_read` is this rule, `claimed` the
node's).

**Mail is being rejected.** Read the reason first; it is all the server keeps of such a message:

```sh
journalctl -u haso-mcp -o cat | jq -cR 'fromjson? | select(.event | startswith("household.mail"))'
```

| `reason` | Meaning | Do |
|---|---|---|
| `sender_not_listed` | the From address is not in `mail.allowed_senders` (or there are several) | add the address, restart; nothing else makes a sender welcome |
| `not_authenticated` | the TOPMOST `Authentication-Results` header is not your provider's, or does not say `dmarc=pass` for the sender's own domain | open a rejected message in the `Rejected` folder and compare the header's first word with `mail.authserv_id`; a sender whose domain publishes no DMARC policy cannot be accepted, by design |
| `too_large` | more than 256 KB | send text, not attachments |
| `unreadable` | no text part at all, a `From` or `Content-*` header over 2 KB (long enough to stall the parser), or a message the parser or the notes store could not take | - |

`household.mail.poll_failed` names the cause in `error_type`, never the server's words: `error` is a refused
log-in (the password, see below); `gaierror`, `TimeoutError` or `ConnectionRefusedError` is the network or
the host name; `SSLCertVerificationError` is the provider's certificate (verification cannot be switched
off); `refused_COPY` is a missing `Rejected` folder (create it in the mailbox); `refused_FETCH` or
`refused_SEARCH` is the mailbox itself, and passes; `NotesError` is the notes directory (full, not
writable, or `notes/mail/` has reached 2,000 stored messages: delete old files). The poll retries by itself, doubling its delay up to an hour, and mail it could not store or
file stays unseen until it can. Accepted mail is a note under `notes/mail/`; delete the file to
remove it. A note is named by the day its message says it was sent; one named by the day it ARRIVED
had no `Date` header the server could use (missing, unreadable, before 1970 or over a day ahead).

**Rotating the mailbox password.** Change it at the provider, write the new one on line two of
`mail.credentials_file` (keep the file `chmod 600`, owned by the server's user; the server refuses to start
on a file that group or others can read), then `sudo systemctl restart haso-mcp`: the file is read once, at
start-up. Expect `household.mail.poll_failed` between the two steps and none after the restart.

## 7. Reading `insights` once a week

`haso-mcp insights` sums up the audit log: who asked for what, what was refused and why, which sentences the
house did not understand, how the witness button is used, and how long calls took. It is offline and
read-only: it opens the audit files in `data_dir` and asks Home Assistant nothing, so it works with the
server stopped. It must read the REAL data directory as the service's user (the files are that user's
alone), so it does not go through the `haso` function of section 1, whose data directory is a throw-away.
**Who can run it:** whoever can read those files, which is the service's user and root (hence the `sudo`
below), and nobody else. It takes no API key and no scope: the FILES it reads hold the words of sentences
the house handled or refused (the report itself lists only MISSED sentences, which the log keeps as a
digest), and the machine's file permissions are what protects them, not `operator:transcripts`, which
governs the operator MOUNT only (`docs/CONTRACTS.md` section 9).
It names a token file because `standalone` settings must, and never opens it:

```sh
# The last 7 days. Another span: --since 36h, --since 30d. To graph it: --json.
sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
  -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
  -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
  /opt/haso-mcp/bin/haso-mcp insights
```

It reaches as far back as the log does: `audit_max_mb` times `audit_keep_files` plus one. At the defaults
that is 300 MB: months of a household's traffic, but only about 3.4 days of ONE voice key running flat
out at its default limits (about 64 KB a minute). For 8 weeks of that worst case set `audit_keep_files`
to 100 (about 5 GB), or lower `act_per_minute` and `read_per_minute` for nodes that need less. The first line
names the first record it read (`the first at ...`): later than the start of the stretch means the log does
not reach back that far. With no record at all it says on standard error which file it looked in; check
`HASO_MCP_DATA_DIR` before you believe a quiet week. What to read:

| Paragraph | What it tells you | What to do |
|---|---|---|
| Requests per client and tool | who uses the house, and how their calls ended: one column per way a call ends (ok, partial, refused, asked to confirm, unavailable, miss), and a row adds up to `calls` | a client you do not recognise, or one that is busy at night: section 2. A high `unavailable` count means Home Assistant (or, for the notes tools, the notes directory) was down for those calls |
| Refusals by reason | `rate_limited` in the hundreds is a node in a loop or a key in the wrong hands; `tainted_session` is people asking for actions after a calendar, notes or web question (by design; after a calendar or notes question only while household.yaml's `reads_taint` is true); `never_tier` is somebody asking for a door; `out_of_scope` is a client asking for something outside its key's reach (the client itself was answered a plain miss, by design) | `haso-mcp policy-explain` says why one request is refused; `haso-mcp reach` shows a key's reach, and `key_alone` or `witness_scope` of clients.yaml widens it if it should reach |
| Fast-path misses | sentences the house did not recognise, the most frequent first; each went on to the node's language model, which is slower. EVERY turn the fast path did not take is counted, questions and small talk included, so only some rows are house commands. A sentence the house understood and policy refused is not here but under Refusals | teach the house the ones that are: add an alias to the entity in Home Assistant, or a routine to policy.yaml, or a line to its `phrases`: a sentence that names a routine WHOLE runs it at once, as `run_routine` (`docs/CONTRACTS.md`, `handle_utterance`). A regular English plural (`-s`, `-es`, `-ies`) of a name written in the singular needs no alias: such a sentence is asked again in the singular, and `act` matches it too (`docs/CONTRACTS.md`, `act`). An irregular plural ("shelves", "children"), a one-word plural that other entities of the room also hold ("lamps"), and a singular said for a name written in the plural ("lounge blind" for "Lounge Blinds") still need an alias for the fast path |
| Witness | what asked for a button press, how often one came, and how long people took (p50, p95) | asked for often and seldom given: the button is in the wrong place, or the thing belongs in a routine; a p95 near `challenge_ttl_s` of policy.yaml (45 s unless you set it) means people only just make the deadline |
| Actions, dry runs | what really ran, how many of those were an `undo`, and how many calls only asked "what would happen" | many undos after one kind of request: the fast path or the model misunderstands it |
| Request duration per tool | p50 and p95 in milliseconds; a call that waited for a witness includes the wait | a p95 of `find` or `query` in seconds: Home Assistant's recorder is slow (`ha.request.timed_out`) |

The audit log keeps the WORDS of a sentence only when the house handled or refused it; for a miss it keeps
a SHA-256 digest (`docs/CONTRACTS.md` section 9), so a missed sentence shows as `(words not kept; sha256
3fa9c1d2e07b)`. Check a guess against it, written exactly as the node heard it:

```sh
# Does it begin with the digits the report shows?
printf '%s' 'put the telly on' | sha256sum
```

Calls recorded before `duration_ms` existed have no duration and are left out of that paragraph.

## 8. Home Assistant over TLS on the home network

The server connects OUT to Home Assistant and sends its long-lived token on every connect. Over `ws://` to
another machine that token crosses the network unencrypted, so the server refuses to start unless
`ha_allow_cleartext` is set. Three ways to give it `wss://`, the least disruptive first. None of them has
been run against this server yet: UNVERIFIED.

1. **A TLS proxy in front of Home Assistant on a second port; port 8123 stays as it is.** Nothing else in
   the house changes: phones, dashboards, scripts and tunnels keep using what they use today. On Home
   Assistant OS that is the "NGINX Home Assistant SSL proxy" add-on, listening on 443 and forwarding to Home
   Assistant. It needs a certificate for a NAME, and this server trusts what the machine's own trust store
   trusts, so the simplest is a publicly trusted one: a name in a domain you own that resolves to Home
   Assistant's PRIVATE address (for example `ha-lan.example.net` -> `192.0.2.10`), issued by the "Let's
   Encrypt" add-on with a DNS challenge, which needs no port open to the internet. Home Assistant must trust
   the proxy: Settings -> System -> Network, trusted proxies, the add-on network. Then:
   `ha_url: wss://ha-lan.example.net/api/websocket`. Some routers refuse to resolve public names to private
   addresses (DNS rebind protection): allow that one name, or add it to the speaker machine's hosts file.
2. **A certificate from a private authority.** Works the same way, but this server has no setting for a CA
   file: add the authority to the trust store of the machine the server runs on.
3. **Home Assistant's own `ssl_certificate`.** It moves the WHOLE instance to https on 8123, and everything
   that used `http://` stops working until it is changed: companion apps' internal URL, dashboards, tunnels,
   scripts. Only when all of those are ready.

Or run both on one machine and write `ws://localhost:8123/api/websocket` or
`ws://127.0.0.1:8123/api/websocket`: a link to `localhost` or to a literal loopback address is never
called cleartext; any other name is. Until one of these is in place,
`ha_allow_cleartext: true` is an honest setting on a wired or otherwise trusted home network: the server
starts, and says `ha.link.cleartext` at every start so that it is not forgotten.

## 9. Making the house say something

Nothing calls this server. An automation writes a sentence into a TEXT HELPER; the server, which already
mirrors every state change, reads it and queues it for every voice node that lists the helper
(`docs/CONTRACTS.md` section 6). Home Assistant holds no key and needs no URL.

1. **Create the helper**, in Home Assistant: Settings -> Devices & services -> Helpers -> Create helper ->
   Text. Name it (Elm Cottage: "House notice", which becomes `input_text.house_notice`), maximum length 255,
   and leave the rest. One helper per node gives announcements for one room; one helper that several nodes
   list is a whole-house announcement.
2. **Find its reference.** With an operator key, `entity_get` on `input_text.house_notice` shows `platform`
   (`input_text`) and `unique_id`: a reference survives a rename, an entity id does not.
3. **List it** under the voice client in clients.yaml and raise `serial`; the server picks the file up within
   5 seconds. Leave `tainted` out unless ONLY fixed-text automations write this helper: whoever can write it
   decides what the node says, and a tainted announcement bars house actions in the session that hears it.

   ```yaml
       announce_from:
         - entity: {domain: input_text, platform: input_text, unique_id: "(from step 2)"}
           # priority: high      # spoken at once, even over media
           # tainted: false      # only for a helper that nothing but fixed-text automations write
   ```

4. **Check it:** `haso-mcp lint` (section 1 says how to run it as the service) reports a reference that does
   not resolve to exactly one entity.
5. **Write the automation** (`examples/home-assistant/automation_washing_done.yaml`): `input_text.set_value`
   with the sentence, a delay of a few seconds, then `input_text.set_value` with an EMPTY value. Only a
   CHANGE is spoken, so without the clearing step the same sentence is never said twice.
6. **Try it:** Developer tools -> Actions -> `input_text.set_value`. The log says `announce.pulled`
   (`clients`: how many nodes got it) and one `outbox.queued` per node; the node speaks within 30 seconds, at
   once when it holds its listen stream. `announce.dropped` says why nothing was queued: `duplicate` (the
   helper still held that sentence: clear it), `empty`, `baseline` (the helper had only just appeared),
   `house_not_synced` (the mirror was loading: try again), `rate_limited` (more than `announce_per_minute`,
   12, for that node), `outbox_full`, `store_failed`. No `announce.*` line at all: no client lists that helper,
   or step 4 has something to say.

What was in the helper while the server was down, restarting or reconnecting is never spoken afterwards: an
announcement is for the moment, and a restart must not replay an old one.

## 10. The weather, and where the house is

The `weather` tool reads Home Assistant's OWN weather entity. This server calls no weather service and
needs no key of any provider: whatever forecast your Home Assistant already has is what a speaker can be
asked about ("what's the weather tomorrow?"). Without the `weather` key in `policy.yaml` the tool is not
listed at all. Where the house is, for everything else local, is the `location` tool at the end of this
section.

1. **Give Home Assistant a weather entity**, if it has none (many installations get `weather.forecast_home`
   when they are set up). In the GUI: Settings -> Devices & services -> Add integration -> search
   "Meteorologisk institutt" (Met.no) -> accept the home location Home Assistant already stores. Any
   weather integration will do, as long as its entity offers a daily and an hourly forecast (Developer
   tools -> Actions -> `weather.get_forecasts` on the entity shows what it answers).
2. **Find its reference.** With an operator key, `entity_get` on the entity id (`weather.forecast_home`)
   shows `platform` (`met` for Met.no) and `unique_id`: a reference survives a rename, an entity id does
   not. In the GUI the same two are in Settings -> Devices & services -> Entities -> the entity -> the
   cogwheel, and in `config/.storage/core.entity_registry`.
3. **Name it in `policy.yaml`**, with the house's time zone, raise `serial`, restart:

   ```yaml
   weather:
     entity: {domain: weather, platform: met, unique_id: "(from step 2)"}
     timezone: Europe/London
   ```

   `timezone` is an IANA name and defaults to `UTC`. "Today" and "tomorrow" are whole days of it, so a
   house far from Greenwich that leaves it out gets the wrong day for part of every day.
4. **Check it.** `haso /opt/haso-mcp/bin/haso-mcp lint` reports `weather: entity weather/met/... does not resolve to exactly one
   entity` when the reference is wrong; until it resolves, the tool answers "I can't look that up right
   now." A node then lists `weather` beside `find` and `query`, under the same `read_per_minute` limit.

What leaves the server is typed and nothing else: a condition of Home Assistant's fifteen words (anything
else is `unknown`), numbers inside fixed ranges, times the server wrote. No sentence of the weather
provider (an attribution, an alert text) is ever passed on, so a forecast cannot talk to the language
model, and asking for the weather does not end house control for the conversation as reading a calendar
does (while household.yaml's `reads_taint` is true, section 6). The exact shape is in `docs/CONTRACTS.md`
section 3.1. If `now` answers and a forecast comes back EMPTY, or as "I can't look that up right now.",
while Home Assistant's own weather card shows one, the integration answers `weather.get_forecasts` in a
shape this server does not know (rows it cannot read are dropped; an envelope it cannot read is refused):
that is a bug to report, with the output of step 1's Developer tools call, its entity id replaced by a
made-up one (UNVERIFIED against a real Home Assistant: `README.md` "Status").

### Where the house is: the `location` tool

"What's on near here this weekend?", "how far is it to the coast?", "when does the sun set?". A language
model can answer those only if it knows where the house is, and the house knows: Home Assistant holds the
home's location, its country and its time zone in its own configuration (the Home zone, and the location
Met.no was given in step 1). The `location` tool reads that configuration with the WebSocket command
`get_config`, which every Home Assistant user may send (its own frontend does, for everybody), and
nothing else. Without the `location` key in `policy.yaml` the tool is not listed and the server asks Home
Assistant nothing about where the house is.

1. **Check what Home Assistant holds.** Its settings show the Home zone on the map, the country and the
   time zone. A home nobody named is called "Home"; the tool leaves that name out.
2. **Write the key** in `policy.yaml`, raise `serial`, restart:

   ```yaml
   location:
     decimals: 2                    # 0 to 5: how finely latitude and longitude leave the server
     place: "Elmford, Westshire"    # optional: your own words for where the house is
   ```

   Two decimals is about a kilometre: enough for what is on nearby and when the sun sets, and no finer
   than that. Five is about a metre, which no question about the area needs. `place` is answered as
   written, one line of at most 100 characters: the district and the town a person would say, since
   Home Assistant's own name for the home is often just "Home". Both keys are optional: `location: {}`
   takes both defaults. A bare `location:` with nothing under it is refused, by `lint` and at start-up.
3. **Check it.** A node lists `location` beside `weather`, under the same `read_per_minute` limit, and
   reading it does not end house control: it is the owner's data. What it answers is in
   `docs/CONTRACTS.md` section 3.1; neither the audit trail nor the log holds any of it.

"The house isn't answering right now." while the other tools answer means that Home Assistant's
configuration came back without a latitude and a longitude this server can read. That is a bug to report,
with the fields `latitude`, `longitude`, `country`, `time_zone` and `location_name` of
`config/.storage/core.config` as they are SHAPED, their values replaced by made-up ones (UNVERIFIED
against a real Home Assistant: `README.md` "Status").

## 11. Shopping and to-do lists

"Add milk to the shopping list", "what's on the list?", "tick off milk". The lists are Home Assistant's
OWN to-do entities, so they are also the lists on the household's phones and dashboards. This server
reaches ONLY the lists `household.yaml` names; without its `todo` key the three tools are not listed.

1. **Give Home Assistant a list**, if it has none. In the GUI: Settings -> Devices & services -> Add
   integration -> "Local to-do" (name it, for example "Jobs"), or "Shopping list". An integration that
   syncs a list from elsewhere works the same way, as long as it creates an entity of the domain `todo`.
2. **Find its reference.** With an operator key, `entity_get` on the entity id (`todo.shopping_list`,
   `todo.jobs`) shows `platform` (`shopping_list`, `local_todo`) and `unique_id`: a reference survives a
   rename, an entity id does not. In the GUI the same two are in Settings -> Devices & services ->
   Entities -> the entity -> the cogwheel, and in `config/.storage/core.entity_registry`.
3. **Name it in `household.yaml`** (section 6 sets that file up) and restart. `name` is the household's
   own short word for the list, in lower case: it is what a person says and the only thing a speaker
   picks a list by. `default` is the list meant when nobody names one.

   ```yaml
   todo:
     default: shopping
     lists:
       - {name: shopping, entity: {domain: todo, platform: shopping_list, unique_id: "(from step 2)"}}
       - {name: jobs, entity: {domain: todo, platform: local_todo, unique_id: "(from step 2)"}}
   ```

4. **Check it.** `haso /opt/haso-mcp/bin/haso-mcp lint` reports `todo list jobs: todo/local_todo/... does
   not resolve to exactly one entity` when a reference is wrong; until it resolves, that list answers
   "The house isn't answering right now." and is never read out as empty. The node's key needs the
   scopes `household:read` (to read a list) and `household:write` (to add and to tick off).

**What to expect.** Whoever shares a list can write into it, so its items are handed to the language
model as untrusted data. By default READING a list ends house control and list writing for that
conversation, exactly as reading a calendar or a note does: say the wake word again and ask afresh. With
`reads_taint: false` in household.yaml it ends neither, and the tools tell the model so; change the node
in the same step (section 6). Adding and ticking off end nothing either way. `todo_done` ticks an item
only when exactly ONE open item has that name (case does not count); otherwise it says so and changes
nothing. There is no delete, no rename and no due date. The audit trail holds the list's name and the
dictated words of every call (`text`, withheld from an operator key without `operator:transcripts`); no
log line holds either. If a list that Home Assistant shows stays "not answering" while `lint` is clean,
the integration answers `todo.get_items` in a shape this server does not know: that is a bug to report,
with the output of Developer tools -> Actions -> `todo.get_items` on the entity, the item texts and the
entity id replaced by made-up ones (UNVERIFIED against a real Home Assistant: `README.md` "Status").

## 12. The names a node's speech to text is given

A node reads `house://vocabulary` with its own key and hands what it reads to its speech to text as a
spelling aid: the names a person at that node is likely to say, so that a far, quiet name is written down
as the house spells it (`docs/CONTRACTS.md` section 4). The node logs only how many it was given. When a
name is still misheard, read the list as that node does, on the machine that runs this server:

```sh
# Once: the node's key as a header line in a file only you can read, so that the key is never on a
# command line. Its one line is: Authorization: Bearer, a space, and the key.
install -m 0600 /dev/null ~/kitchen-node.header
"${EDITOR:-nano}" ~/kitchen-node.header

# The list: one phrase a line, the most likely first.
curl -s http://127.0.0.1:8765/voice/mcp -H @"$HOME/kitchen-node.header" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: resources/read' \
  -H 'Mcp-Name: house://vocabulary' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "resources/read",
       "params": {"uri": "house://vocabulary",
                  "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                            "io.modelcontextprotocol/clientCapabilities": {}}}}' \
  | jq -r '.result.contents[0].text // .error'
```

It is one of that node's own reads: audited as one, and counted against its `read_per_minute`. Every
refusal answers `{"code": -32602, "message": "Unknown resource"}` alike (a key without `house:read`, a
suspended key, the rate limit, a mirror that is loading again after a registry change); the audit trail
holds the true reason.

The list begins with the node's own room and that room's aliases, then what THIS node ran most (counted
from the audit trail when the server starts and every ten minutes, so a new habit shows within ten), the
other rooms, the routines, then the rest of what the key may read, lights first. A name that is not in it
is, from the likeliest cause on:

- **out of the key's reach:** outside its scopes in `clients.yaml`, or on a NEVER list;
- **not a name:** its owner hid the entity in Home Assistant (one Home Assistant hid itself, a light
  group's member, is named), it is a setting or a diagnostic reading (its entity category), or it has no
  name of its own, only its id;
- **never named:** a script (said as its routine), the weather, a calendar, a to-do list, a part of Home
  Assistant such as a speech or notify entity, or a scene that `policy.yaml` does not audit;
- **not sayable:** more than six words or 48 characters once its punctuation and symbols are read as
  spaces, or a character other than a letter, a digit, a space and `' - . &`;
- **cut:** the list stops at 150 phrases or 3,000 characters, the likeliest first (`wc -l` and `wc -c` of
  the output).

What helps a name that is in the list and still misheard is an alias in Home Assistant, written as people
say it: an alias follows its name in the list.

## 13. Agent scenes: list and delete them

With `agent_scenes: {max_scenes: 20}` in `policy.yaml` a speaker can be told "save this as date night":
it asks "Shall I save the Lounge as date night?", and on a yes keeps how the lights of that room look.
"Date night", said later, sets them so again, under every rule a light is under when it is told directly
(`docs/CONTRACTS.md` section 3.1). The scenes are this server's own, in `agent_scenes.json` of `data_dir`:
Home Assistant never sees one, and no Home Assistant scene, script or automation is created. Without the
key there are none, and the two tools are not listed. A speaker cannot delete a scene, nor replace one of a
room its key cannot read; you delete them here.

Both commands are offline, as `insights` is (section 7): they read the file of the REAL data directory as
the service's user, take no key, and work with the server stopped. They do not go through the `haso`
function of section 1, whose data directory is a throw-away:

```sh
# Every scene: its id, name, room, how many lights, when and by which speaker it was saved.
sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
  -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
  -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
  /opt/haso-mcp/bin/haso-mcp scenes list
# The same as JSON, for a dashboard: {"scenes": [{"id", "name", "area", "lights", "saved_at", "saved_by"}]}
#   ... haso-mcp scenes list --json
# Delete one by the id the list shows. Exit 1: no scene has that id.
#   ... haso-mcp scenes delete sc-6Qm2
```

A house's own dashboard runs exactly these, as the service's user, with no language model in between.
Never as plain root: a scenes file root wrote is one the server cannot read (section 3 says how to hand a
file back with `chown`).
The running server notices a deletion within 5 seconds: from then on the scene is not run, not named to
a model, and not spelt by a speaker's speech to text (`scenes.loaded` in the log, with how many are
left). Every deletion is a `scene / deleted` record in the server's audit trail, by the scene's id; every
save a `scene / saved` or `replaced` record, which names the speaker:

```sh
sudo jq -c 'select(.kind == "scene")' /var/lib/haso-mcp/audit.jsonl
```

A scene's NAME is in no audit record and no log line: it is somebody's words, kept in the scenes file
alone. Whoever can run the commands above, the service's user and root, can read every name.

**Something is wrong.** `scenes list` exits 2, or the log says `scenes.store.failed`: the file cannot be
read or written. `error_type` `SceneStoreError` with `operation` `load` is a file that is no scenes file
(damaged, or edited by hand): the server keeps the scenes it had and saves nothing new until it is
repaired, so move it aside (`agent_scenes.json.bad`) to start with none. `put` is a save that failed:
the disk (section 3 has the checks), or a hung one (`TimeoutError`). A speaker says "I can't keep any more
scenes. Delete one first." when `max_scenes` are kept: delete one here, or raise the number and restart.

## 14. Anything else

`docs/TELEMETRY.md` section 3 lists the events worth an alert and why; `docs/MAINTAINING.md` section 3 says
which log events, spans and metrics to read first for each symptom.
