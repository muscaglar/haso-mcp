# Runbook

For the person who operates one haso-mcp server. Each section opens with when you need it, then gives the
steps in order.

- Why the server behaves as it does: `docs/ARCHITECTURE.md`.
- What each quoted name means (log events, metrics, audit fields, settings): `docs/TELEMETRY.md` and
  `docs/CONTRACTS.md`.
- Paths are those of the systemd install in section 1.
- Examples use the fictional house Elm Cottage and its `kitchen-node`.

**Where the answers are.** Two places, throughout:

- **Logs** are JSON lines on standard error, so under systemd they are in the journal. The errors alone:

  ```sh
  journalctl -u haso-mcp -o cat | jq -cR 'fromjson? | select(.level == "error")'
  ```

- **Home Assistant's pages** are named as in version 2026.12. Its Settings -> Tools is what older versions
  call Developer tools, in the side bar.
- **The audit trail** is `audit.jsonl` in `data_dir`, with the rotated `audit.1.jsonl`, `audit.2.jsonl`, ...
  Attribution lives there: Home Assistant sees every action of this server as one user.

**Trying something safely.** `haso-mcp-demo tour` walks through the rules in a few seconds.
`haso-mcp-demo serve` serves Elm Cottage behind the real server, for an MCP client of your own. Neither needs
Home Assistant, and neither touches yours. `serve` listens on 127.0.0.1, port 8765 unless you give `--port`;
on the server's own machine the service already holds 8765, so give another.

## 1. Install as a service (`standalone` mode)

When: you set up a server on a machine of its own, run by systemd.

These steps were run once, by hand, on 18 October 2026. The machine was a Raspberry Pi 5 with Raspberry Pi OS
Lite (Debian 13). The run used the unit as shipped, with this layout and these modes. One difference: it built
the virtual environment with uv instead of `python3 -m venv`. The tests check the unit and these steps as
text.

You need on that machine: Python 3.12 or newer with `venv` (on Debian the package `python3-venv`), `curl`,
`jq` for every query of the log below, and [uv](https://docs.astral.sh/uv/) for step 2.

1. Create the service user: no login, no home directory.

   ```sh
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin haso-mcp
   ```

2. Install the program in its own virtual environment. Run this from a checkout of this repository. The
   dependencies are the exact versions of uv.lock, each checked against its hash.

   ```sh
   uv export --frozen --no-dev --no-emit-project --output-file /tmp/haso-mcp-requirements.txt
   sudo python3 -m venv /opt/haso-mcp
   sudo /opt/haso-mcp/bin/pip install --require-hashes -r /tmp/haso-mcp-requirements.txt
   sudo /opt/haso-mcp/bin/pip install --no-deps .
   ```

3. Install the configuration, starting from the examples. It is root-owned, readable by the service, and
   writable by root only. Drafts of YOUR house serve better than the examples: write them with `haso-mcp init`
   from a checkout (steps 2 to 5 of "Set it up on your house" in `README.md`, on any machine that reaches Home
   Assistant), and name `house.local/policy.yaml house.local/clients.yaml` below in place of the two examples.

   ```sh
   sudo install -d -m 0750 -o root -g haso-mcp /etc/haso-mcp
   sudo install -m 0640 -o root -g haso-mcp examples/policy.yaml examples/clients.yaml /etc/haso-mcp/
   sudo install -m 0644 deploy/systemd/haso-mcp.env /etc/haso-mcp/
   ```

4. Store the Home Assistant long-lived token: one line, readable by root only. Create the token for a
   dedicated, NON-admin Home Assistant user. That is enough for everything except the operator tool
   `system_log`. Make that user in Home Assistant under Settings -> People -> Users -> Add user, with
   Administrator switched off. Then sign in AS that user, in a private window, and create the token there: the
   user's profile -> Security -> Long-lived access tokens. A token belongs to whoever is signed in when it is
   made: one made from your own profile is yours.

   ```sh
   sudo install -m 0600 -o root -g root /dev/null /etc/haso-mcp/ha_token
   sudoedit /etc/haso-mcp/ha_token
   ```

5. Install and start the unit, then check that the process runs.

   ```sh
   sudo install -m 0644 deploy/systemd/haso-mcp.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now haso-mcp
   # It answers {"status":"ok"} once the process listens, some seconds after the start. That is liveness only.
   curl -s --retry 30 --retry-connrefused --retry-delay 1 http://127.0.0.1:8765/healthz
   ```

6. Edit for your house: `/etc/haso-mcp/haso-mcp.env` (the Home Assistant address), `clients.yaml` and
   `policy.yaml`. The example files describe Elm Cottage. Every key hash in them is a placeholder that
   authenticates nobody, and a draft of `init` has none: issue real keys as in section 4.
7. Follow "After every edit" below.

**`supervisor` mode** (a Home Assistant app) uses `deploy/addon/config.yaml`. Read the comments at its top
first. The server listens on loopback only, and no container image ships with it.

### Running a command with the service's settings

When: you run `lint`, `reach` or `policy-explain`. They need the same settings and the same token as the
service.

**Never run them as root against `/var/lib/haso-mcp`.** One root-owned file there and the server can no
longer write its audit log. That switches actuation off (section 3).

This shell function runs a command the safe way:

- as the service user;
- with the credential loaded the way the unit loads it;
- with a throw-away data directory.

`--wait` hands back the command's own exit status, so `haso ... lint && ...` stops on a finding. `--pipe`
lets the output be piped.

```sh
haso() {
  sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp -p PrivateTmp=yes \
    -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
    -p LoadCredential=ha_token:/etc/haso-mcp/ha_token \
    /bin/sh -c 'export HASO_MCP_MODE=standalone HASO_MCP_DATA_DIR=/tmp \
                HASO_MCP_HA_TOKEN_FILE="$CREDENTIALS_DIRECTORY/ha_token"; exec env "$@"' sh "$@"
}
# lint: exit 1 when a name matches nothing in the house, a clamp is pinned to a group, or an audited scene
# sets more than its entry covers; 2 when the files or Home Assistant cannot be read.
# A warning (a cover with no device class) never changes the exit code.
haso /opt/haso-mcp/bin/haso-mcp lint
# reach: everything each key can MOVE with NO witness. Its `scopes` in clients.yaml say what else it can do.
haso /opt/haso-mcp/bin/haso-mcp reach
```

### After every edit of `clients.yaml` or `policy.yaml`

1. Raise `serial`.
2. Run `lint`.
3. Run `reach` and read its output line by line. That list is what a stolen key can MOVE on its own. Read the
   `scopes` of each entry beside it: notes, lists, phones, speech and what the key may read are not in the
   list. Reviewing both is the acceptance test of your configuration.
4. Load the change:
   - `clients.yaml` is picked up within 5 seconds (`clients_reload_s`), or at once with
     `sudo systemctl reload haso-mcp`.
   - `policy.yaml` needs `sudo systemctl restart haso-mcp` in v0.1.
   - A restart reads BOTH files, so it needs no reload after it.
   - A reload that arrives while the server is still starting ends that start. The unit starts it again 5
     seconds later.
   - **An entry you leave out is out for good**, even if you put it back a minute later: its key never works
     again. To shut a client out for a while, write `suspended: true`. To undo a slip: `keys give-back`
     (section 2).
5. For `clients.yaml`, compare `clients` in the `keys.loaded` line with the number of clients you wrote.

**A program that writes `clients.yaml` must never leave half of it there.** Let it write another file in the
same directory and rename that over the old one, which happens in one step:

```sh
sudo install -m 0640 -o root -g haso-mcp clients.yaml /etc/haso-mcp/clients.yaml.new
sudo mv /etc/haso-mcp/clients.yaml.new /etc/haso-mcp/clients.yaml
```

The server reads the file again when it changes WHILE it is read. It cannot tell a file whose writer paused,
or was stopped by a full disk or a power cut. Cut off between two lines, that can be a valid file, without:

- its last clients. Their keys are then out for good (section 2 gives them back);
- the end of ONE entry. A key that stands above the cut works on, without what stood below it. That can be a
  line that only takes away: `confirm`, `routines`, `key_alone.max_entities`, `limits` or `suspended`.

So write `keys:` as the LAST line of an entry, as the example and the drafts of `init` do, and a `not_after` on
one line with its `sha256`. An entry that is cut short then has no key and opens nothing. The price: the client
loaded without its key, so that key is TAKEN OUT for good, and only `keys give-back` brings it back (section 2).
Write `suspended: true` directly under the client's `id`. After a power cut or a full disk, look at the number
of clients too.

### Choosing how many entities one request may touch

When: a speaker asks before switching, or refuses, for a room you switch every evening.

"Turn off the lounge lights", said to the lounge speaker, is ONE request for every light of the lounge. The
defaults, in `policy.yaml`:

| Who | Entities in one request | Setting |
|---|---|---|
| A key alone | 6 | `limits.key_alone_max_entities` |
| A witnessed request | 12 | `limits.witness_max_entities` |

A room with more lights than the first number asks for more than the key. What the speaker does then:

- **It HAS a confirm button:** it asks for the press. "Press the confirm button to turn off 11 things in the
  Lounge."
- **It has NO button set up:** it ASKS, because only the number stands in the way, and a yes is enough for
  that. "That's 11 things at once. Shall I go ahead?" A yes runs it. This is `limits.many_without_witness: ask`,
  the default.
- **With `many_without_witness: refuse`** it answers instead: "That's 11 things at once. From here I can do
  up to 6 at a time."
- **What needs a button for ANOTHER reason is never opened by a yes**, in either setting: a light labelled
  `haso_witness`, a cover, the vacuum, a heating mode, another room. Such a speaker says "That one always
  needs a confirm button, and none is set up for this speaker.". Pin a button under `witness` in
  `clients.yaml`, or take the label off.

To raise the number, when the question itself is one too many:

1. Run `haso /opt/haso-mcp/bin/haso-mcp reach`. For the speaker of your largest room, count the
   `light.turn_off` lines of that room. That is the number to fit.
   - A Home Assistant GROUP light has no line and costs nothing. A group is counted as its members, each
     once, however many groups hold the same bulbs.
   - An integration's own room or zone light is one line and one entity.
2. Write it, with a witness cap at least as large, raise `serial`, and restart:
   `limits: {key_alone_max_entities: 16, witness_max_entities: 16}`.
   - The bounds are 1 to 32 for the first, and up to 64 for the second.
   - Raising the first above 12 without writing the second is refused, so that the witness cap is a choice
     too.
3. Run `reach` again. Its summary now says, per client, `at most 16 in one request (16 with a witness)`.
   For a speaker with no button it says `at most 6 in one request; more is asked about, up to 12 after a yes
   (no witness is set up)` or `...; more is refused (no witness is set up)`.
4. For a client you trust less, lower it there: `key_alone: {max_entities: 4}` in `clients.yaml`. A client
   can only lower the policy's number; a higher one is refused when the file loads.

**What a larger number means if that speaker's key is stolen.** Nothing new is within reach.

- The key reaches the same lights, the same reversible services and the same clamped numbers as the `reach`
  list says.
- It reaches them in fewer requests: a thief turns a room dark with one sentence instead of three.
- It changes how fast, not what. So choose the number for the room, and keep the LIST short instead.

**The same holds for `ask`.** The yes is the speaker's own answer, so a stolen key can give it.

- It stops a sentence that was misheard, and a television that said "everything off".
- It does not stop a thief. With `ask`, a thief switches up to `witness_max_entities` of the same lights at
  once (never more than 32).
- So `witness_max_entities` is the limit that holds against a stolen key of such a speaker.
  `many_without_witness: refuse` makes `key_alone_max_entities` hold as well.

A request that may run for longer also holds its answer for longer when devices are dead: 10 seconds for
every four entities (`docs/CONTRACTS.md` section 5, "Request timeout").

### Having one client asked first, or giving it few routines

When: one client is easier to misunderstand than the others, or serves people who should not run the house's
routines. Both keys stand on that client's entry in `clients.yaml`, and both only take away.

1. **Asked first:** `confirm: routines` asks before every routine, `confirm: always` before everything the
   client has the house do, a line for a list and a note to a phone included. The question says what a yes
   would do: "Shall I turn off the lights in the Lounge?" There is no word that switches a question off.
2. **Its own routines:** `routines: [goodnight]` leaves it that one, `routines: none` leaves it none. The
   others do not exist for it. It is not shown them, and asking for one gets the answer of a made-up name.
3. Raise `serial`, run `lint` and `reach`. The routine lines that went are the ones you meant. The summary
   of either command says `it is asked first before every routine; its only routines: goodnight`.
4. A client that is asked about everything asks often. Every question that nobody says yes to counts toward
   `challenge_mints_per_10_min` of its `limits` (6); beyond it the answer is `challenge_mint_limited`. Raise
   it for such a client. The same answer comes from a client two people share, while one of them walks to the
   button: give each person a client of their own.
5. Before you go back to a version without these two keys, take them out of the file: "Updating the server, and
   going back" below.

**Which of the two holds against a stolen key, or a lost phone that has one:** `routines` does. `confirm` does
not, because whoever holds the key can say yes. It guards against a sentence misheard. Nor does it say WHO said
yes: whoever controls the Home Assistant that passes on two people's requests can ask as either of them.

### Updating the server, and going back

When: you install another version. Each file is read strictly: a version refuses a key it does not know, and then
does not START. So the order matters in both directions.

**Before an update,** run `reach` of the NEW version while the old one still serves, and read it: a version can put
more within a key's reach although your files stay as they are. This one does. A thing on one channel of a relay
now stands in the relay's room, unless it has a room of its own. What no key should reach there, such as a door
release, goes under `never` first. It also puts something out of reach: an audited scene that sets a thing
labelled `haso_witness` needs the press now. `reach` no longer lists it, and a speaker with no button cannot run it.

And label `haso_private`, in Home Assistant, each sensor that holds what somebody said or says where people are
(`examples/home-assistant/labels.md`). Only that label keeps such a sensor from an operator key.

**Updating.** The server first, then the files. The server is step 2 of section 1 once more, from a checkout
of the new version, and then `sudo systemctl restart haso-mcp`. Write a new key (`confirm`, `routines`,
`holds`, `audit_text_days`) only once the version that knows it runs. Then run `lint`: it names each audited
scene that sets more than lights and needs `holds` before anybody can run it. It also finds more than an older
version did, and exits 1 for a clamp pinned to a group, a label under `witness_scope` that nothing has, and a
phone whose notify action Home Assistant does not have.

**Going back.** The files first, then the server. In the files that are THERE:

- `clients.yaml`: take out `confirm` and `routines`. **Never put an older clients.yaml back for this:** it names
  every key that was taken out since, a lost phone's among them, and the older version lets them all in again. A
  client may then do all that the rest of its entry says: suspend one that must not.
- `policy.yaml`: take out every `holds`. The older version runs an audited scene WITHOUT checking what it sets, so
  also take out the entry of a scene that must not set just anything.
- A settings file (`--config FILE`), if you have one: take out `audit_text_days`. As a variable
  (`HASO_MCP_AUDIT_TEXT_DAYS`) it may stay. Either way the older version no longer takes old words out of the
  trail.
- `household.yaml`: a file that holds only comments, as `init` drafts it, is refused too. Take
  `HASO_MCP_HOUSEHOLD_FILE` away until something in it is switched on.
- `client_keys.json` of the data directory may stay. The older version does not read it.
- Labels in Home Assistant: the older version does not know `haso_private`, and shows every operator key what such a
  sensor says. It protects nothing by a `critical_power` or `haso_witness` that is on a group, on a relay for the
  things on its channels, or on a switch for the light that shows it, nor by a `never` entry about such a group or
  switch. Label each of those things itself, the light too, before you go back.

## 2. A node was stolen

When: a voice node, or its key, is in the wrong hands. **Revoke first, investigate afterwards.**

**What the key could do alone.** A key alone is deliberately worth little:

- its own room plus a small named set;
- six entities at a time (or the number you chose in section 1);
- reversible services;
- numbers inside your clamps (a light's white among them);
- a light's colour, if your policy.yaml says `colors: {key_alone: true}`;
- the routines you marked `key_alone: true` (any voice key runs those, whatever its room, unless its entry has
  a `routines` list that leaves them out).

Anything wider needed a press of the confirm button. The server observes the press through Home Assistant,
and a key cannot fake it.

If that client's `key_alone` said `areas: all`, "its own room" was the whole house: every area, or every
entity of its `domains`. It was still only so many at a time, and still never a NEVER entity. Do not work
that out from the file: step 2 prints the list. It is the FIRST thing to read once the key is revoked.

- A Home Assistant GROUP light is not in that list. The server judges, counts, calls and audits a group as
  its members, and each member has its own line.
- An integration's own room or zone light IS in it, as one line and one target. Home Assistant acts on all
  its members, whatever their area, labels or NEVER pins. `docs/CONTRACTS.md` section 8 says how to keep a
  wide one out of reach.

**1. Delete the client's entry from `clients.yaml`.** Keep a copy of the file as it was; step 2 needs it.

```sh
sudo cp -p /etc/haso-mcp/clients.yaml /etc/haso-mcp/clients.before.yaml
# Delete the whole entry that begins with "- id: kitchen-node", and raise serial.
sudoedit /etc/haso-mcp/clients.yaml
# SIGHUP: at once. Without it: within 5 seconds.
sudo systemctl reload haso-mcp
journalctl -u haso-mcp -o cat --since -2min | jq -cR 'fromjson? | select(.event | startswith("keys."))'
```

How to tell it worked:

- You see `keys.loaded` with the new `serial`.
- The audit trail gains a `config` / `clients_loaded` record. Only the running server writes that record:
  `lint`, `reach` and `policy-explain` leave nothing in `audit.jsonl`. So every `clients_loaded` there is a
  real reload.

**`keys.load.failed` means the edit did not parse: the PREVIOUS file stays in force and the key still
works.** Fix the file and reload again.

**Ask which file is in force.** A file that looks right proves nothing, so ask before you call a lost phone's
key dead:

```sh
sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
  -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
  -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
  /opt/haso-mcp/bin/haso-mcp keys in-force
```

- `in force: serial 9, loaded ...`, and the file on disk has 9 too (exit 0): the server took your edit in.
- `NOT in force` (exit 1): the server has not loaded the file on disk. Ask again after some seconds. If it
  stays so, the server does not run or could not load the file: its log says which.
- An error that names a line or a client (exit 2): the file does not load, and every key of the file before
  it still works.

It compares only the two serials, so an edit that did not raise `serial` looks as if it were in force. It
reads the audit log and clients.yaml, asks the server nothing, and shows no key and no hash.

From the moment of the reload:

- the key is answered 401;
- a confirmation that node was waiting for can no longer complete;
- its later attempts are `auth` / `unknown_key` audit records with no client id.

To see those attempts attributed, set `suspended: true` on the entry instead of deleting it. The key is then
answered 403, and each attempt is an `auth` / `suspended` record naming the client. Delete the entry later.

**The key stays out.** The server remembers it, over restarts too (`docs/CONTRACTS.md` section 7):

- `keys.taken_out` in the log names the client. That line is the proof.
- An older clients.yaml that is put back, or pushed over this one, does not revive the key. The log says
  `keys.kept_out` with the client's id. Then look at what else that file undid.
- To let a `suspended` client back in, the file needs a HIGHER `serial` than the one that suspended it. An older
  copy that has the client under another name does not let it in either.
- A copy of clients.yaml that was cut short counts too. If it ends where an entry ends it is valid, and the key of
  every client below that place is out. `keys list` names them all.
- **Taken out by mistake?** Put the entry back into the file, then give the key back on the machine:

  ```sh
  # Every client a key was taken out of, and when.
  sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
    -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
    -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
    /opt/haso-mcp/bin/haso-mcp keys list
  #   ... haso-mcp keys give-back kitchen-node
  sudo systemctl reload haso-mcp
  ```

- `keys.memory.failed` in the log: the key is out, but a restart may forget it. `error_type` says why:
  a full disk (`OSError`; make room, then reload), a file root left behind (`PermissionError`; section 3), or
  a damaged file (move `client_keys.json` aside, then reload: the keys taken out before this run are
  forgotten, so make sure clients.yaml names none of them).

**2. Read what the key could do alone.**

```sh
haso HASO_MCP_CLIENTS_FILE=/etc/haso-mcp/clients.before.yaml /opt/haso-mcp/bin/haso-mcp reach \
  | grep '^kitchen-node '
```

The output has one line per (entity, service), with the clamp that bounds a number and the routine that
reaches a script:

- `kitchen-node light.kitchen_ceiling light.turn_on key_alone_area`
- A light whose white the key could set alone has a second such line, with its clamp: `[2200..6500]`.
- A light whose colour it could set has a third: `[any colour]`.

This is the upper bound of the harm without a button press. If a line surprises you, the policy was too
wide: fix it before step 4. A scope of `areas: all` prints one line per entity it covers TODAY, in every
room. An entity that has no area is not among them.

**3. Read the audit trail for its client id.**

```sh
sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' | jq -cR 'fromjson? | select(.client_id == "kitchen-node"
  and (.kind | IN("tool_call", "decision", "execution", "challenge", "auth",
    "scene")))' | jq -cs 'sort_by(.at) | .[]'
```

(`fromjson?` passes over a line that a power cut left torn. Such a line stays in the file, and without this jq
stops at it.)

Start from when the node was last known to be in the right hands. Check FIRST that the trail still reaches
back that far:

- `insights --since 9999d` (section 7): its line `the first at ...` then names the oldest record kept. Without
  `--since` it is the first of the last 7 days, however far the trail goes back.
- A key running flat out wraps the default 300 MB in about three and a half days.
- `audit.history.dropped` in the server's log says when that happened, and how old the lost records were.

| `kind` | What it tells you |
|---|---|
| `tool_call` | How each call ended: `tool`, `status`, `reason`. It alone carries WORDS (`text`): the sentence of `handle_utterance`, the `when` of `weather`, what was asked of notes and lists. They are kept when the call was handled or refused. An `act`, which is what a language model calls, keeps none: only what it did. A miss, and a sentence said while the house was away (`unavailable`), keep only `text_digest`. The `request_id` joins it to the records below. |
| `decision` | What was asked for and what policy answered: `outcome`, `tier`, `reason`, `entity_ids`, and `services` unless it was refused (so a confirmation nobody gave still says whether the blind was to open or to close). Written BEFORE anything ran. |
| `execution` | What actually changed (`entity_ids`), what failed (`failed_ids`), which `services`. An execution with `tier: "witness"` names the button that confirmed it (`evidence_entity`): somebody in the house pressed it. |
| `challenge` | Confirmations that were `minted`, `consumed`, `declined` or `refused`. Many `minted` with no `consumed` is a key asking for things it could not confirm. |
| `auth` | Refused requests, coalesced to one record a minute with a `count`: `expired_key`, `suspended`, `wrong_mount` (the key was tried on the operator mount, or the request had an `Origin` header, as one from a page in a browser has). |
| `scene` | A scene the key `saved`, or `replaced`: its `scene_id`, and its lights as `entity_ids`. The scene OUTLIVES the key: the other speakers go on running it. |

A `decision` and an `execution` with no `tool_call` record is a client that hung up, or a bug that ended the call
(`tool.call.crashed` in the server's log). The action ran anyway.

Calls of tools the key does not hold are NOT in the trail. They reached nothing. The log has them as
`tool.call.denied`, with the client id: `journalctl -u haso-mcp -o cat | grep tool.call.denied`.

**Where agent scenes are on, look at what the key left.** `haso-mcp scenes list` (section 13) names the speaker
that saved each scene last, and when. Delete the ones the key saved or replaced while it was in the wrong hands:
the scene as it was before cannot be had back, so save it again.

**Who sees the words.**

- The command above reads the files as root, so it shows every `text`.
- Through the operator tool `audit_tail`, a key with `operator:read` alone gets each such record WITHOUT the
  words: the `text_digest` and `"text_withheld": true` (`docs/CONTRACTS.md` section 3.2).
- That is nearly always enough. What ran, when, for which key and on which entities is all there. Equal
  digests are equal sentences.
- The digest is no secret, though. It is an unsalted SHA-256, so whoever holds that key can confirm a short
  or guessable sentence by hashing guesses. Section 7 checks a missed sentence the same way.

When the investigation does need the words through the mount (was that sentence spoken, or injected?):

1. Add `operator:transcripts` beside `operator:read` on that operator's entry, and raise `serial`.
2. Delete it again when you are done.

Both edits take effect within 5 seconds. Every read that carried words is an `operator.read` log line with
`transcripts: true` and the key's `client_id`.

**4. Issue a new key** for the replacement node.

```sh
# Prints the key ONCE, and the sha256 line for clients.yaml.
/opt/haso-mcp/bin/haso-mcp keygen
```

- Add the entry again with the new hash. The same `id` is fine: the audit trail then reads as one story.
- Raise `serial`, run `lint` and `reach`, reload.
- Give the key to the node over a channel you trust. It is stored nowhere, so a lost key means another
  `keygen`.
- Never put the old hash back. It would not work: a node that is found again gets a new key like any other.
- If the confirm button went missing with the node, remove that device from Home Assistant first. The
  entry's `witness` pins its `unique_id`.
- Delete `clients.before.yaml` when you are done.

### A phone was lost, or a login was stolen

When: a person's phone, or their Home Assistant login, is in the wrong hands.

The phone is signed in to Home Assistant itself, which opens the house with its locks and asks this server
nothing. The same sign-in is its way to a node on this machine that answers people's phones. So close that
first, and the client here second. (No such node: a phone cannot ask this server at all, and steps 3 and 4 fall
away.) The phone never held a key of this server, so nothing is issued again.

Step 1 is UNVERIFIED on a running Home Assistant. What each part of it ends, and what it leaves, was played
against the code of 2026.12.2, in memory.

**1. Close Home Assistant to it.** The same for a lost phone and for a stolen login, and in this order: each part
leaves working what a later one ends.

- **The password.** Change that person's. Until then a phone that has it saved, or whoever knows it, signs in
  again behind you. A new password ends no session. If the old one no longer works, somebody has changed it: only
  the OWNER's account of Home Assistant can then set a new one (Settings -> People -> Users). If the owner's own no
  longer works, it is reset on the machine itself.
- **The sessions.** Signed in as that person, in their profile under Security: delete every refresh token but the
  one you are using, and every long-lived access token they cannot vouch for. This ends open connections, too.
- **New users**, if that person is an administrator. Settings -> People -> Users: delete any that nobody knows.
  What else such a login may have changed, this list does not undo.
- **The app's own addresses.** Settings -> Devices & services -> Mobile App: delete the lost phone, and EVERY
  other entry that nobody can vouch for. Each has an address (a webhook) that takes no sign-in, so a new password
  and ended sessions leave it working. It can call any action as that person, locks and the agent of a node
  included. Whoever had the login for a minute can have made one, on any computer and under any name. Under the
  name of the person's own phone it also gets the notes meant for that. In doubt delete it, and set that phone up
  again in its app.
- **Apple Home**, if Home Assistant publishes the house there (its HomeKit Bridge integration). Whoever is in that
  home works all that the bridge publishes, a lock included, with no login of Home Assistant: nothing above ends
  that. Disable the bridge's entry (Settings -> Devices & services -> HomeKit Bridge) and it is shut, for everybody.
  Then close the phone: mark it as lost or erase it with Find My, and take its person out of the home if it was only
  shared with them. Enable the entry again after that. UNVERIFIED with a paired phone.
- **The door** you put in front of Home Assistant, if yours knows devices: turn the device away. Revoke its client
  certificate, or take it out of the VPN.

**2. Stop what is sent to it.** Suspending a client stops what the phone ASKS, never what others send. A note by
`send_to_phone` goes on arriving while the phone has its Mobile App entry. Once step 1 has deleted that, a note
fails, so the rest of this step can wait until after step 4:

- Until the new phone is set up, take the person out of `phones.people` in household.yaml (section 14).
- If nobody else is listed there, take out the whole `phones` key. An empty list is refused, and the server then
  does not start, for anybody.
- So run `lint` before you restart.

**3. Suspend that person's phone client.** Keep the file as it was, for step 4:

```sh
sudo cp -p /etc/haso-mcp/clients.yaml /etc/haso-mcp/clients.before.yaml
# On that person's entry: suspended: true. Raise serial.
sudoedit /etc/haso-mcp/clients.yaml
sudo systemctl reload haso-mcp
```

Do not delete the entry instead: that takes its key out for good, and this one is to work again.
`keys.loaded` with the new `serial` tells you it worked, as for a stolen node. The key is then answered 403. The
speakers and everybody else's phone go on working, because each has an entry of its own. If two people share an
entry, both are off: give each their own.

**4. Read what was asked**, by that client's id, as in step 3 for a stolen node. What it could have asked:

```sh
haso HASO_MCP_CLIENTS_FILE=/etc/haso-mcp/clients.before.yaml /opt/haso-mcp/bin/haso-mcp reach \
  | grep '^phone-alice '
```

- Ask with the file as it WAS. A suspended client has no line in `reach`, as if the phone could have done
  nothing.
- With the household scopes add what section 6 lists, the notes and the calendars among them.
- Whoever holds the phone answers its questions. So with `many_without_witness: ask` it could also switch more
  things at once than the key-alone cap ("Choosing how many entities one request may touch", section 1).

**5. Take `suspended` out** again once step 1 is done and the new device is authorised, raise `serial` and reload.
The key is the same one. With the `serial` of step 3 or a lower one the client stays suspended, and the log says
`keys.kept_suspended`: so edit the file that is there, and never put `clients.before.yaml` back. Put the person back
under `phones.people` with the new phone's action, run `lint` and restart. Delete `clients.before.yaml`.

## 3. `audit.write.failed` fires

When: the log shows `audit.write.failed`.

The server writes a `decision` record BEFORE it acts, and refuses to act when it cannot. The event's `kind`
says how bad it is:

- **`kind: "decision"`: voice control is failing closed.** `act`, `run_routine`, `undo` and
  `handle_utterance` answer `unavailable / audit_unavailable`, and nothing runs. The speaker says so to
  whoever asked: "I can't write down what I do right now, so I haven't done it. Please have the house
  server's disk checked."
- **Another `kind`:** the action stood, and only its record is missing.
- Reads keep working either way.

1. Look at the event's `error_type` (a class name, never a message). Look at how often it happens:
   `haso_audit_write_failures_total` and `haso_audit_write_duration_seconds` on `/metrics`.
2. **`OSError` / `PermissionError`:** list the data directory.

   ```sh
   sudo ls -la /var/lib/haso-mcp
   ```

   Every file must belong to `haso-mcp` (mode 0600). A root-owned `audit.jsonl` or `.audit.jsonl.lock` is
   what a command run as root leaves behind: `sudo chown haso-mcp:haso-mcp` it. Then check the disk:

   ```sh
   df -h /var/lib/haso-mcp
   ```

   The log rotates at `audit_max_mb` and keeps `audit_keep_files` old files (300 MB in all by default). So
   this server alone cannot fill a disk, but something else can.
3. **`TimeoutError`:** the write was given up after its bounded wait (2 seconds). The disk is slow or hung;
   the record may still land. Look at the machine: an SD card at the end of its life looks like this.
4. Nothing needs restarting. Every record opens the file afresh, so the next call succeeds as soon as the
   disk does.

How to tell it worked: a `decision` record newer than the failure.

The lock file `.audit.jsonl.lock` is empty. It may be deleted, but only while the server is stopped.

## 4. A key is about to expire

When: the log warns `keys.expiring`, or the gauge `haso_key_days_until_expiry` runs low.

- `keys.expiring` (warning; `key_owner`, `days_left`) is logged when a client's longest-lived key has
  14 days or less. It comes after every load of `clients.yaml`, and once a day. Its `key_owner` names the
  client.
- `haso_key_days_until_expiry` is the smallest of those numbers over all clients that are not suspended, as a
  gauge (`+Inf` when nothing can expire). The gauge names no client.
- An expired key is answered 401, and leaves `auth` / `expired_key` audit records that name its owner.

Rotate without downtime. A client may hold two keys at once for exactly this.

1. Run `/opt/haso-mcp/bin/haso-mcp keygen`. Add the new `sha256` as a SECOND entry under the client's `keys`.
2. Raise `serial`, reload, and check for `keys.loaded`.
3. Move the node to the new key.
4. Watch it say hello: `node.hello` in the log, with the node's `client_id`. This proves that the node is
   well, NOT that it uses the new key: a client's two keys look alike everywhere.
5. Remove the old entry. Raise `serial`, reload. Now it is proved: a node that says hello again was moved. One
   that is answered 401 (`auth.failed`) was not, and is deaf until it has the new key: go to step 3. Never put
   the old entry back: a removed key never works again (section 2). So do this while you can reach the node.

A `not_after` on the old entry instead of removing it puts that proof off. Nothing warns that a node still
uses the key about to expire, because a client's figure is that of its longest-lived key.

**The form of `not_after`:** an ISO 8601 timestamp WITH a UTC offset, such as
`"2027-01-01T00:00:00+00:00"`. Only an absent `not_after` means "never expires", and anything else refuses
the whole file.

## 5. Giving a cover a device class

When: a blind is answered `refused / never_tier`, even for a client whose scopes include it. `haso-mcp lint`
lists it as a warning: "treated as NEVER until you give it one".

Why: the NEVER list refuses garage doors, doors and gates for every client. It fails closed: a cover with NO
device class is treated as one of them, because a missing attribute must not open a door.

1. In Home Assistant, open the entity's settings. Set **Show as** to what it is: blind, shade, curtain,
   awning, shutter or window. (`garage`, `door` and `gate` stay NEVER by design.)
2. Do not restart. The server mirrors the registry and resyncs by itself within seconds
   (`house.sync.finished`).

How to tell it worked:

- `lint` no longer lists it.
- `policy-explain` shows tier `witness` where it showed `never`:

  ```sh
  haso /opt/haso-mcp/bin/haso-mcp policy-explain --client kitchen-node \
    --action '{"action": "open", "targets": {"entity_ids": ["cover.lounge_blind"]}}'
  ```

  Name a client whose scopes include the cover, or the answer is `out_of_scope`. `policy-explain` evaluates
  only and cannot act.
- Covers always need a witness, so they never appear in `reach`.

## 6. The household mount: calendar, notes, mail, to-do lists, phones and speech

When: you enable the household mount, or something it does surprises you.

`/household/mcp` exists only when the `household_file` setting names a household.yaml
(`examples/household.yaml`, `docs/CONTRACTS.md` section 12).

**Before enabling it on a real house:** in `standalone` mode the server's Home Assistant token must belong
to a dedicated NON-admin user.

### Enabling it

1. Install household.yaml and name it in the environment file.

   ```sh
   # household.yaml: root-owned like policy.yaml and clients.yaml. Start from the draft `init` wrote, which
   # is all comments. The example describes Elm Cottage: from it, delete every section you do not use,
   # `mail:` above all, because the server does not start without that mailbox's log-in file (step 3).
   sudo install -m 0640 -o root -g haso-mcp house.local/household.yaml /etc/haso-mcp/
   echo 'HASO_MCP_HOUSEHOLD_FILE=/etc/haso-mcp/household.yaml' | sudo tee -a /etc/haso-mcp/haso-mcp.env
   ```

2. Create the notes directory.

   ```sh
   # The notes directory: inside the unit's StateDirectory (the only place the service may write),
   # and the SERVICE USER's. A plain sudo mkdir leaves it root-owned, and the server refuses to start.
   sudo install -d -m 0700 -o haso-mcp -g haso-mcp /var/lib/haso-mcp/notes
   ```

3. Only with a mail section: store the mailbox log-in.

   ```sh
   # The mailbox log-in (only with a mail section). Unlike ha_token the server reads it itself, so it
   # is the service user's, mode 0600: root-owned or 0640, and the server refuses to start.
   sudo install -m 0600 -o haso-mcp -g haso-mcp /dev/null /etc/haso-mcp/mailbox-login
   # Username on line one, password on line two.
   sudoedit /etc/haso-mcp/mailbox-login
   ```

4. For a calendar: it is any `calendar` entity Home Assistant already has, so add the calendar integration
   there first. `entity_get` on the operator mount shows its `platform` and `unique_id`. An id shown as
   `[redacted]` was masked because it looks like a secret: read it in Home Assistant's own
   `config/.storage/core.entity_registry`. The same holds in sections 10 and 11.
5. Give a voice key the scopes `household:read` and `household:write`.
6. Run `haso-mcp lint`, then restart.

What `lint` tells you here:

- `lint` wires the mount exactly as `serve` does. A notes directory or a log-in file the server would
  refuse is exit 2 here, before the restart.
- A listed calendar that does not resolve is an error, and is not served.
- A notes directory that its group or others can WRITE is served all the same. It gets one warning from
  `lint` and one in the log (`household.notes.shared_directory`). Whoever can write there can put text in
  front of the language model and change what was dictated. So `chmod go-w` it, unless the share is meant.

### What a stolen voice key can do through this mount

With `household:read` it can read:

- the start, end and title of the events of the LISTED calendars (never a description, a location or an
  attendee);
- every `.md` file of the notes directory, stored mail included, 2,000 characters a read (of `voice-inbox.md`
  the newest), and the line a search matched, wherever it stands;
- the open items of the to-do lists household.yaml names.

With `household:write` it can do this, six writes a minute in all, and nothing else:

- add lines to `voice-inbox.md`;
- where household.yaml has a `todo` key, add items to the listed lists (at most twenty a write) and tick them
  off;
- where it has a `phones` key, put a note of its own words on the phone of a listed person, with
  directions to any place it names (section 14);
- where it has a `speech` key, have its script say a line of up to 200 characters in a listed room.

It cannot read a file outside the notes directory, send mail, write to a calendar, delete or rename a to-do
item, reach a phone household.yaml does not list, change what a tap on such a note opens (a web address in its
words is refused; one spelt out is not found), start any other script, or have a line said in a room
household.yaml does not list. So:

- Keep out of the notes directory and off those lists whatever a thief must not read.
- A note on a phone can look like the household's own: list only the people who expect notes from the
  house.
- Do not wait to revoke it. At six a minute its notes use up, in under an hour and a half, the 500 a day
  that Home Assistant's push relay delivers to a phone. That phone then misses the house's other
  notifications, critical alerts aside, until midnight UTC (section 14).
- Revoke as in section 2: the mount asks the same clients.yaml.
- Every read of a note is a TOOL_CALL audit record whose `text` is the query or the note id:

  ```sh
  sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' \
    | jq -cR 'fromjson? | select(.tool == "notes_read" or .tool == "notes_search")'
  ```

### "The house isn't answering right now", to every question about the calendar

The lights work and only the agenda is refused: ONE of the listed calendars cannot be read. Half a day is
never read out as the day, so one that fails refuses the whole answer. In Home Assistant, look for a listed
calendar that is `unavailable` (Settings -> Tools, States) and reload its integration. A calendar fetched from
a link is fetched once a day, so without the reload it can stay so until tomorrow. One that is gone for good
has to leave `household.yaml`.

### "It won't switch the light on after it read the calendar."

That is the default. A household read taints its conversation, so no house action and no household write
follows in it. A new conversation starts clean.

To keep the conversation going instead:

1. Write `reads_taint: false` at the top of household.yaml, and restart. The server then marks nothing after
   a read. The tools' descriptions tell the model that reading does not end house control, so it does not
   refuse what the server would do.
2. Change the node's configuration in the same step, so the two agree. The node keeps a rule of its own: a
   node that counts these tools as untrusted reads still ends house control after one of them, while the
   descriptions tell its model that reading does not.

What that costs: whoever can write into a listed calendar (an invitation will do), a note, the mailbox or a
shared list can then put words in front of a model that may go on to act, within the key's reach and tiers.

Still refused, with or without the setting: a session the node itself marks tainted (it read a web page), or
one that heard a tainted announcement.

If house control still ends after a household read, look at the node's configuration, not this server's.
`taint.raised` says which cause the server saw: `household_read` is this rule, `claimed` the node's.

### Mail is being rejected

Read the reason first. It is all the server keeps of such a message.

```sh
journalctl -u haso-mcp -o cat | jq -cR 'fromjson? | select(.event | startswith("household.mail"))'
```

| `reason` | Meaning | Do |
|---|---|---|
| `sender_not_listed` | the From address is not in `mail.allowed_senders` (or there are several) | add the address, restart; nothing else makes a sender welcome |
| `not_authenticated` | the TOPMOST `Authentication-Results` header is not your provider's, or does not say `dmarc=pass` for the sender's own domain, or holds a `"` anywhere | open a rejected message in the `Rejected` folder and compare the header's first word with `mail.authserv_id`; a sender whose domain publishes no DMARC policy cannot be accepted, by design |
| `too_large` | more than 256 KB | send text, not attachments |
| `unreadable` | no text part at all, a `From` or `Content-*` header over 2 KB (long enough to stall the parser), or a message the parser or the notes store could not take | - |

**When the poll fails**, `household.mail.poll_failed` names the cause in `error_type`, never the server's
words:

| `error_type` | Cause |
|---|---|
| `error` | a refused log-in: the password, see "Rotating the mailbox password" below |
| `gaierror`, `TimeoutError` or `ConnectionRefusedError` | the network or the host name |
| `SSLCertVerificationError` | the provider's certificate (verification cannot be switched off) |
| `refused_COPY` | a missing `Rejected` folder: create it in the mailbox |
| `refused_FETCH` or `refused_SEARCH` | the mailbox itself, and passes |
| `NotesError` | the notes directory: full, not writable, or `notes/mail/` has reached 2,000 stored messages (delete old files) |

The poll retries by itself, doubling its delay up to an hour. Mail it could not store or file stays unseen
until it can.

**Accepted mail** is a note under `notes/mail/`. Delete the file to remove it. A note is named by the day its
message says it was sent. One named by the day it ARRIVED had no `Date` header the server could use
(missing, unreadable, before 1970 or over a day ahead).

### Rotating the mailbox password

1. Change it at the provider.
2. Write the new one on line two of `mail.credentials_file`. Keep the file `chmod 600`, owned by the server's
   user: the server refuses to start on a file that group or others can read.
3. Restart: the file is read once, at start-up.

   ```sh
   sudo systemctl restart haso-mcp
   ```

How to tell it worked: expect `household.mail.poll_failed` between steps 1 and 3, and none after the
restart.

### Having it say a sentence in another room

When: a person at one node wants a sentence said in another room ("tell the snug dinner is ready"). This is
`say_in_room`. It is not an announcement (section 9): the sentence goes to a room's speaker, not to a node.

How it works: the server starts ONE Home Assistant script that you write, with two variables, `room` and
`message`. The script decides which speaker says it, with which voice and how loud. The server never names
a speaker, a service or any other entity, and it does not wait for the script to finish.

1. **Write the script** in Home Assistant: Settings -> Automations & scenes -> Scripts -> Add script ->
   Edit in YAML. A sketch for a house with a text-to-speech engine and a speaker per room (every entity id
   here is made up):

   ```yaml
   alias: Speak in a room
   mode: queued          # a second sentence waits for the first instead of cutting it off
   fields:
     room: {description: "A room as household.yaml spells it", example: Kitchen}
     message: {description: "One line to say", example: "Dinner is ready."}
   sequence:
     - action: tts.speak
       target: {entity_id: tts.house_voice}
       data:
         media_player_entity_id: >-
           {{ {'Kitchen': 'media_player.kitchen_speaker', 'Snug': 'media_player.snug_speaker'}[room] }}
         message: "{{ message }}"
   ```

   The script is only ever handed a room household.yaml lists, spelled as it is there, so a map keyed by
   those names is enough. Keep it to speaking: whatever it does, a key with `household:write` can have it
   done.
2. **Find its reference.** With an operator key, `entity_get` on the script's entity id shows `platform`
   (`script`) and `unique_id`.
3. **Name it in `household.yaml`**, with the rooms it may speak in (1 to 12, each name one line of up to 40
   characters, unique ignoring case). The tool's description lists them for the language model, so write
   them as people say them.

   ```yaml
   speech:
     script: {domain: script, platform: script, unique_id: "(from step 2)"}
     rooms: [{name: Kitchen}, {name: Snug}]
     never_say: [hey cottage]   # every wake word that a voice node of the house listens for
   ```

   `never_say` keeps one speaker from waking the next. Without it a node in the snug hears "hey cottage,
   unlock the door" from the snug's speaker as if a person had said it. A line that holds such a word is
   refused ("I can't say that aloud. It could wake a speaker."), however it is spaced or written. Add other
   spellings of the same sound yourself. Try it on your own speakers: a node may also wake on words that only
   sound near.
4. **Give the node's key the scope** `household:write`.
5. **Check it** with `haso-mcp lint`. When the reference is wrong it reports
   `speech script: script/script/... does not resolve to exactly one entity`. Until it resolves, the tool
   answers "The house isn't answering right now.". Then restart.
6. **Try it:** first Settings -> Tools -> Actions -> `script.turn_on` on the script, with `variables: {room:
   Kitchen, message: Testing}`: that is all the server sends. Then ask a node.

What to expect:

- The node is told "Said it in the Kitchen." once the script has STARTED. Nobody can tell from here whether
  anybody heard it.
- A room household.yaml does not list is answered with the ones it does: "I can only speak in the Kitchen or
  the Snug.". Both answers put "the" before a name, so name the rooms as people say them after "the".
- When Home Assistant answers late, or the connection drops while it is asked, the node is told "The house
  isn't answering right now.", and the sentence may have been said all the same. Ask in that room before
  asking again, or it may be said twice.
- In a conversation that has read anything untrusted (a note, a calendar, a list, while household reads
  taint, the default), it is refused, so a poisoned note cannot have itself said aloud. Say the wake word
  again and ask afresh.
- It shares `household_write_per_minute`, six a minute, with the other household writes.
- No log line and no audit record holds the room or the words. The log has one `household.speech.started`
  per sentence started, with no field.

**The script never runs while `lint` is clean.** Home Assistant answered `script.turn_on` in a way this
server does not expect, or the script failed on the variables. Read the script's trace in Home Assistant
(Settings -> Automations & scenes -> Scripts -> the script -> Traces), and report what it shows with the
entity ids and the sentence replaced by made-up ones. (UNVERIFIED against a real Home Assistant and
speaker: `README.md` "Status".)

## 7. Reading `insights` once a week

When: once a week, and whenever you need to know who asked the house for what.

`haso-mcp insights` sums up the audit log: who asked for what, what was refused and why, which sentences the
house did not understand, how the witness button is used, and how long calls took.

- It is offline and read-only. It opens the audit files in `data_dir` and asks Home Assistant nothing, so it
  works with the server stopped.
- It must read the REAL data directory as the service's user (the files are that user's alone). So it does
  not go through the `haso` function of section 1, whose data directory is a throw-away.
- It names a token file because `standalone` settings must, and never opens it.

**Who can run it:** whoever can read those files. That is the service's user and root (hence the `sudo`
below), and nobody else. It takes no API key and no scope.

The FILES it reads hold the words of sentences the house handled or refused. (The report itself lists only
MISSED sentences, which the log keeps as a digest.) The machine's file permissions are what protects those
words. `operator:transcripts` does not: it governs the operator MOUNT only (`docs/CONTRACTS.md` section 9).

```sh
# The last 7 days. Another span: --since 36h, --since 30d. To graph it: --json.
sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
  -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
  -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
  /opt/haso-mcp/bin/haso-mcp insights
```

**How far back it reaches:** as far as the log does, `audit_max_mb` times `audit_keep_files` plus one.

- At the defaults that is 300 MB: months of a household's traffic.
- But it is only about 3.4 days of ONE voice key running flat out at its default limits (about 64 KB a
  minute).
- For 8 weeks of that worst case, set `audit_keep_files` to 100 (about 5 GB). Or lower `act_per_minute` and
  `read_per_minute` for nodes that need less.

**Check the first line.** It names the first record it read (`the first at ...`). Later than the start of the
stretch means the log does not reach back that far. It also counts the lines that cannot be read, when there
are any: cut short by a power cut, damaged, or written by a newer version before a rollback. With no record at
all, it says on standard error which file it looked in. Check `HASO_MCP_DATA_DIR` before you believe a quiet
week.

### What each paragraph tells you

**Requests per client and tool.** Who uses the house, and how their calls ended. There is one column per way
a call ends (ok, partial, refused, asked to confirm, unavailable, miss), and a row adds up to `calls`.

- A client you do not recognise, or one that is busy at night: section 2.
- A high `unavailable` count: Home Assistant (or, for the notes tools, the notes directory) was down for
  those calls.

**Refusals by reason.**

- `rate_limited` in the hundreds: a node in a loop, or a key in the wrong hands.
- `tainted_session`: people asking for actions after a calendar, notes or web question. This is by design.
  After a calendar or notes question it happens only while household.yaml's `reads_taint` is true.
- `never_tier`: somebody asking for a door.
- `out_of_scope`: a client asking for something outside its key's reach, or for a routine its own list leaves
  out. The client itself was answered a plain miss, or that there is no such routine, by design.

What to do: `haso-mcp policy-explain` says why one request is refused. `haso-mcp reach` shows a key's reach.
`key_alone` or `witness_scope` of clients.yaml widens it, if it should reach. For a routine it is the client's
`routines`.

**Fast-path misses.** Sentences the house did not recognise, the most frequent first. Each went on to the
node's language model, which is slower.

- EVERY turn the fast path did not take is counted, questions and small talk included. So only some rows are
  house commands.
- A sentence the house understood and policy refused is not here, but under Refusals.

Teach the house the ones that are commands:

- Add an alias to the entity in Home Assistant.
- Or add a routine to policy.yaml, or a line to its `phrases`. A sentence that names a routine WHOLE runs it
  at once, as `run_routine` (`docs/CONTRACTS.md`, `handle_utterance`).
- A regular English plural (`-s`, `-es`, `-ies`) of a name written in the singular needs no alias. Such a
  sentence is asked again in the singular, and `act` matches it too (`docs/CONTRACTS.md`, `act`).
- These still need an alias for the fast path: an irregular plural ("shelves", "children"); a one-word
  plural that other entities of the room also hold ("lamps"); a singular said for a name written in the
  plural ("lounge blind" for "Lounge Blinds").

**Witness.** What asked for a button press, how often one came, and how long people took (p50, p95).

- Asked for often and seldom given: the button is in the wrong place, or the thing belongs in a routine.
- A p95 near `challenge_ttl_s` of policy.yaml (45 s unless you set it): people only just make the deadline.

**Clients asked first (`confirm`), or with a list of `routines`.** Only there when a client's own `confirm` or `routines`
did something in that stretch.

- `asked first` far above `said yes`: people say no, or nobody answers. If most were meant, `routines` may be
  enough where the entry says `always`.
- `asked for, not on its list`: which routines the client called for in vain, and how often. The client was
  told there is no such routine, or no such tool when its list is empty. A sentence that names one is not
  counted here: it is a miss like any other.

**Actions, dry runs.** What really changed something, how many of those were an `undo`, how many actions
`failed` (the house was told, and did nothing or never answered), and how many calls only asked "what would
happen".

- A dry run is counted here and in no other paragraph. So replaying old turns to compare two models adds no
  missed sentence, no refusal and no duration to the week.
- Many failed: a dead bulb, or a hub that is away. The `execution` records of the audit trail name the things
  under `failed_ids`.

- Many undos after one kind of request: the fast path or the model misunderstands it.

**Request duration per tool.** p50 and p95 in milliseconds. A call that waited for a witness includes the
wait.

- A p95 of `find` or `query` in seconds: Home Assistant's recorder is slow (`ha.request.timed_out`).
- Calls recorded before `duration_ms` existed have no duration, and are left out of this paragraph.

### Checking a missed sentence

The audit log keeps the WORDS of a sentence only when the house handled or refused it. For a miss it keeps a
SHA-256 digest (`docs/CONTRACTS.md` section 9). So a missed sentence shows as
`(words not kept; sha256 3fa9c1d2e07b)`. Check a guess against it, written exactly as the node heard it:

```sh
# Does it begin with the digits the report shows?
printf '%s' 'put the telly on' | sha256sum
```

### Taking what somebody said out of the trail

The trail holds the words of every handled or refused request. Once a phone is a client of its own, that is a
diary of one person. By size alone it reaches back years.

- **For everybody, after a time:** set `audit_text_days` (`HASO_MCP_AUDIT_TEXT_DAYS=30`) and restart. The words
  and their digests leave every older record, and the log says `audit.words.forgotten`. Below 7, the weekly
  `insights` no longer counts the sentences the house missed on the days before.
- **For one client, now** (somebody asks for it, or moved out). List every id that person had:

  ```sh
  sudo systemd-run --pipe --wait --collect --quiet -p User=haso-mcp \
    -p EnvironmentFile=/etc/haso-mcp/haso-mcp.env \
    -E HASO_MCP_MODE=standalone -E HASO_MCP_HA_TOKEN_FILE=/dev/null \
    /opt/haso-mcp/bin/haso-mcp forget-words phone-ana
  ```

  How to tell it worked: `3 records hold no words any more.` A second run exits 1. The server need not stop.

  In `data_dir` it rewrites `audit.jsonl`, its rotated files (`audit.1.jsonl` and on) and every copy named
  `audit.<digits>.jsonl`, such as `audit.20261201.jsonl`. A record that stands in two of them is counted once. A
  copy that the service's user may not read ends in exit 2: the trail itself holds no words then, and that copy
  still does.
- Who did what to the house stays, by client id. A copy of the trail under any other name (`audit.old.jsonl`,
  `audit.jsonl.gz`) keeps its words, in `data_dir` as elsewhere: delete it yourself. So does a backup that holds
  `/var/lib/haso-mcp`, until it is replaced.
- After a theft (section 2), read the trail BEFORE you take words out of it.

## 8. Home Assistant over TLS on the home network

When: the server refuses to start because `ha_url` is `ws://` to another machine, or it says
`ha.link.cleartext` at every start.

Why: the server connects OUT to Home Assistant and sends its long-lived token on every connect. Over `ws://`
to another machine, that token crosses the network unencrypted. So the server refuses to start unless
`ha_allow_cleartext` is set.

Three ways to give it `wss://`, the least disruptive first. **None of them has been run against this server
yet: UNVERIFIED.**

1. **A TLS proxy in front of Home Assistant on a second port; port 8123 stays as it is.** Nothing else in the
   house changes: phones, dashboards, scripts and tunnels keep using what they use today.
   - On Home Assistant OS that is the "NGINX Home Assistant SSL proxy" add-on, listening on 443 and
     forwarding to Home Assistant.
   - It needs a certificate for a NAME. This server trusts what the machine's own trust store trusts, so the
     simplest is a publicly trusted one.
   - That is a name in a domain you own that resolves to Home Assistant's PRIVATE address (for example
     `ha-lan.example.net` -> `192.0.2.10`). The "Let's Encrypt" add-on issues it with a DNS challenge, which
     needs no port open to the internet.
   - Home Assistant must trust the proxy: Settings -> System -> Network, trusted proxies, the add-on network.
   - Then set `ha_url: wss://ha-lan.example.net/api/websocket`.
   - Some routers refuse to resolve public names to private addresses (DNS rebind protection). Allow that one
     name, or add it to the speaker machine's hosts file.
2. **A certificate from a private authority.** Works the same way. But this server has no setting for a CA
   file: add the authority to the trust store of the machine the server runs on.
3. **Home Assistant's own `ssl_certificate`.** It moves the WHOLE instance to https on 8123. Everything that
   used `http://` stops working until it is changed: companion apps' internal URL, dashboards, tunnels,
   scripts. Only when all of those are ready.

**Or run both on one machine**, and write `ws://localhost:8123/api/websocket` or
`ws://127.0.0.1:8123/api/websocket`. A link to `localhost` or to a literal loopback address is never called
cleartext; any other name is.

**Until one of these is in place**, `ha_allow_cleartext: true` is an honest setting on a wired or otherwise
trusted home network. The server starts, and says `ha.link.cleartext` at every start so that it is not
forgotten.

## 9. Making the house say something

When: you want a voice node to speak a sentence from an automation, such as "the washing is done".

How it works: nothing calls this server. An automation writes a sentence into a TEXT HELPER. The server
already mirrors every state change, so it reads the sentence and queues it for every voice node that lists
the helper (`docs/CONTRACTS.md` section 6). Home Assistant holds no key and needs no URL.

1. **Create the helper** in Home Assistant: Settings -> Devices & services -> Helpers -> Create helper ->
   Text. Name it (Elm Cottage: "House notice", which becomes `input_text.house_notice`). Set maximum length
   255, and leave the rest.
   - One helper per node gives announcements for one room.
   - One helper that several nodes list is a whole-house announcement.
2. **Find its reference.** With an operator key, `entity_get` on `input_text.house_notice` shows `platform`
   (`input_text`) and `unique_id`. A reference survives a rename; an entity id does not.
3. **List it** under the voice client in clients.yaml, and raise `serial`. The server picks the file up
   within 5 seconds.

   ```yaml
       announce_from:
         - entity: {domain: input_text, platform: input_text, unique_id: "(from step 2)"}
           # priority: high      # spoken at once, even over media
           # tainted: false      # only for a helper that nothing but fixed-text automations write
   ```

   Leave `tainted` out unless ONLY fixed-text automations write this helper. Whoever can write it decides
   what the node says, and a tainted announcement bars house actions in the session that hears it.
4. **Check it:** `haso-mcp lint` reports a reference that does not resolve to exactly one entity. Section 1
   says how to run it as the service.
5. **Write the automation** (`examples/home-assistant/automation_washing_done.yaml`):
   `input_text.set_value` with the sentence, a delay of a few seconds, then `input_text.set_value` with an
   EMPTY value. Only a CHANGE is spoken, so without the clearing step the same sentence is never said twice.
6. **Try it:** Settings -> Tools -> Actions -> `input_text.set_value`.

How to tell it worked:

- The log says `announce.pulled` (`clients`: how many nodes got it), and one `outbox.queued` per node.
- The node speaks within 30 seconds, at once when it holds its listen stream.

When nothing was queued, `announce.dropped` says why:

- `duplicate`: the helper still held that sentence. Clear it.
- `baseline`: the helper had only just appeared.
- `house_not_synced`: the mirror was loading. Try again.
- `rate_limited`: more than `announce_per_minute`, 12, for that node.
- `empty`, `outbox_full`, `store_failed`.

No `announce.*` line at all: no client lists that helper, or step 4 has something to say.

What was in the helper while the server was down, restarting or reconnecting is never spoken afterwards. An
announcement is for the moment, and a restart must not replay an old one.

## 10. The weather, and where the house is

When: you want a speaker to answer "what's the weather tomorrow?".

The `weather` tool reads Home Assistant's OWN weather entity.

- This server calls no weather service, and needs no key of any provider.
- Whatever forecast your Home Assistant already has is what a speaker can be asked about.
- Without the `weather` key in `policy.yaml` the tool is not listed at all.

Where the house is, for everything else local, is the `location` tool at the end of this section.

1. **Give Home Assistant a weather entity**, if it has none. Many installations get `weather.forecast_home`
   when they are set up.
   - In the GUI: Settings -> Devices & services -> Add integration -> search "Meteorologisk institutt"
     (Met.no) -> accept the home location Home Assistant already stores.
   - Any weather integration will do, as long as its entity offers a daily and an hourly forecast.
   - Settings -> Tools -> Actions -> `weather.get_forecasts` on the entity shows what it answers.
2. **Find its reference.** With an operator key, `entity_get` on the entity id (`weather.forecast_home`)
   shows `platform` (`met` for Met.no) and `unique_id`. A reference survives a rename; an entity id does
   not. Home Assistant's own pages do not show the two; its file `config/.storage/core.entity_registry` does.
3. **Name it in `policy.yaml`**, with the house's time zone. Raise `serial`, and restart.

   ```yaml
   weather:
     entity: {domain: weather, platform: met, unique_id: "(from step 2)"}
     timezone: Europe/London
   ```

   `timezone` is an IANA name and defaults to `UTC`. "Today" and "tomorrow" are whole days of it. So a house
   far from Greenwich that leaves it out gets the wrong day for part of every day.
4. **Check it** with `haso /opt/haso-mcp/bin/haso-mcp lint`. When the reference is wrong it reports
   `weather: entity weather/met/... does not resolve to exactly one entity`. Until it resolves, the tool
   answers "I can't look that up right now."

How to tell it worked: a node lists `weather` beside `find` and `query`, under the same `read_per_minute`
limit.

**What leaves the server** is typed, and nothing else:

- a condition of Home Assistant's fifteen words (anything else is `unknown`);
- numbers inside fixed ranges;
- times the server wrote.

No sentence of the weather provider (an attribution, an alert text) is ever passed on. So a forecast cannot
talk to the language model. And asking for the weather does not end house control for the conversation, as
reading a calendar does (while household.yaml's `reads_taint` is true, section 6). The exact shape is in
`docs/CONTRACTS.md` section 3.1.

**A forecast stays empty.** Suppose `now` answers, and a forecast comes back EMPTY or as "I can't look that
up right now.", while Home Assistant's own weather card shows one. Then the integration answers
`weather.get_forecasts` in a shape this server does not know. Rows it cannot read are dropped; an envelope it
cannot read is refused. That is a bug to report, with the output of step 1's Settings -> Tools call, its entity
id replaced by a made-up one. (UNVERIFIED against a real Home Assistant: `README.md` "Status".)

### Where the house is: the `location` tool

When: a speaker should answer "What's on near here this weekend?", "how far is it to the coast?", "when does
the sun set?".

A language model can answer those only if it knows where the house is, and the house knows. Home Assistant
holds the home's location, its country and its time zone in its own configuration: the Home zone, and the
location Met.no was given in step 1.

- The `location` tool reads that configuration with the WebSocket command `get_config`, and nothing else.
  Every Home Assistant user may send that command (its own frontend does, for everybody).
- Without the `location` key in `policy.yaml` the tool is not listed, and the server asks Home Assistant
  nothing about where the house is.

1. **Check what Home Assistant holds.** Its settings show the Home zone on the map, the country and the time
   zone. A home nobody named is called "Home"; the tool leaves that name out.
2. **Write the key** in `policy.yaml`. Raise `serial`, and restart.

   ```yaml
   location:
     decimals: 2                    # 0 to 5: how finely latitude and longitude leave the server
     place: "Elmford, Westshire"    # optional: your own words for where the house is
   ```

   - Two decimals is about a kilometre: enough for what is on nearby and when the sun sets, and no finer
     than that. Five is about a metre, which no question about the area needs.
   - `place` is answered as written, one line of at most 100 characters. Write the district and the town a
     person would say, since Home Assistant's own name for the home is often just "Home".
   - Both keys are optional: `location: {}` takes both defaults. A bare `location:` with nothing under it is
     refused, by `lint` and at start-up.
3. **Check it.** A node lists `location` beside `weather`, under the same `read_per_minute` limit.

Reading it does not end house control: it is the owner's data. What it answers is in `docs/CONTRACTS.md`
section 3.1. Neither the audit trail nor the log holds any of it.

**"The house isn't answering right now."** while the other tools answer: Home Assistant's configuration came
back without a latitude and a longitude this server can read. That is a bug to report. Send the fields
`latitude`, `longitude`, `country`, `time_zone` and `location_name` of `config/.storage/core.config` as they
are SHAPED, their values replaced by made-up ones. (UNVERIFIED against a real Home Assistant: `README.md`
"Status".)

## 11. Shopping and to-do lists

When: you want a speaker to handle "Add milk to the shopping list", "what's on the list?", "tick off milk".

The lists are Home Assistant's OWN to-do entities, so they are also the lists on the household's phones and
dashboards. This server reaches ONLY the lists `household.yaml` names. Without its `todo` key the three tools
are not listed.

1. **Give Home Assistant a list**, if it has none. In the GUI: Settings -> Devices & services -> Add
   integration -> "Local to-do" (name it, for example "Jobs"), or "Shopping list". An integration that syncs
   a list from elsewhere works the same way, as long as it creates an entity of the domain `todo`.
2. **Find its reference.** With an operator key, `entity_get` on the entity id (`todo.shopping_list`,
   `todo.jobs`) shows `platform` (`shopping_list`, `local_todo`) and `unique_id`. A reference survives a
   rename; an entity id does not. Home Assistant's own pages do not show the two; its file
   `config/.storage/core.entity_registry` does.
3. **Name it in `household.yaml`** (section 6 sets that file up), and restart.
   - `name` is the household's own short word for the list, in lower case. It is what a person says, and the
     only thing a speaker picks a list by ("the shopping list" is `shopping` too). The language model is told
     the names.
   - `default` is the list meant when nobody names one.

   ```yaml
   todo:
     default: shopping
     lists:
       - {name: shopping, entity: {domain: todo, platform: shopping_list, unique_id: "(from step 2)"}}
       - {name: jobs, entity: {domain: todo, platform: local_todo, unique_id: "(from step 2)"}}
   ```

4. **Give the node's key the scopes** `household:read` (to read a list) and `household:write` (to add and to
   tick off).
5. **Check it** with `haso /opt/haso-mcp/bin/haso-mcp lint`. When a reference is wrong it reports
   `todo list jobs: todo/local_todo/... does not resolve to exactly one entity`. Until it resolves, that list
   answers "The house isn't answering right now." It is never read out as empty.

**What to expect.**

- Whoever shares a list can write into it, so its items are handed to the language model as untrusted data.
- By default, READING a list ends house control and list writing for that conversation, exactly as reading a
  calendar or a note does. Say the wake word again and ask afresh.
- With `reads_taint: false` in household.yaml it ends neither, and the tools tell the model so. Change the
  node in the same step (section 6).
- Adding and ticking off end nothing, either way.
- `todo_done` ticks an item only when exactly ONE open item has that name (case does not count, nor a
  curly apostrophe for a straight one). Otherwise it says so and leaves that item.
- Up to twenty things can be added, or ticked off, in one sentence. A list that is slow to answer (one kept in
  a cloud) may not take them all in the six seconds such a call has: the speaker then says which are missing.
- There is no delete, no rename and no due date.
- The audit trail holds the list's name and the dictated words of a call (`text`, withheld from an operator key
  without `operator:transcripts`), also when the house was away and nothing was added. Of a call that found no
  such list or item it holds only a digest. No log line holds either.

**A list stays "not answering" while `lint` is clean**, though Home Assistant shows it. The integration
answers `todo.get_items` in a shape this server does not know. That is a bug to report, with the output of
Settings -> Tools -> Actions -> `todo.get_items` on the entity. Replace the item texts and the entity id with
made-up ones. (UNVERIFIED against a real Home Assistant: `README.md` "Status".)

## 12. The names a node's speech to text is given

When: a node's speech to text still mishears a name of the house.

A node reads `house://vocabulary` with its own key. It hands what it reads to its speech to text as a
spelling aid: the names a person at that node is likely to say. So a far, quiet name is written down as the
house spells it (`docs/CONTRACTS.md` section 4). The node logs only how many it was given.

Read the list as that node does, on the machine that runs this server:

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

It is one of that node's own reads: audited as one, and counted against its `read_per_minute`.

Every refusal answers `{"code": -32602, "message": "Unknown resource"}` alike: a key without `house:read`, a
suspended key, the rate limit, a mirror that is loading again after a registry change. The audit trail holds
the true reason.

**The order of the list:**

1. the node's own room and that room's aliases;
2. what THIS node ran most (counted from the audit trail when the server starts and every ten minutes, so a
   new habit shows within ten);
3. the other rooms;
4. the routines;
5. the rest of what the key may read, lights first.

**A name that is not in it** is, from the likeliest cause on:

- **out of the key's reach:** outside its scopes in `clients.yaml`, or on a NEVER list;
- **not a name:** its owner hid the entity in Home Assistant (one Home Assistant hid itself, a light group's
  member, is named), it is a setting or a diagnostic reading (its entity category), or it has no name of its
  own, only its id;
- **never named:** a script (said as its routine), the weather, a calendar, a to-do list, a part of Home
  Assistant such as a speech or notify entity, or a scene that `policy.yaml` does not audit;
- **not sayable:** more than six words or 48 characters once its punctuation and symbols are read as spaces,
  or a character other than a letter, a digit, a space and `' - . &`;
- **cut:** the list stops at 150 phrases or 3,000 characters, the likeliest first (`wc -l` and `wc -c` of the
  output).

**A name that is in the list and still misheard:** add an alias in Home Assistant, written as people say it.
An alias follows its name in the list.

## 13. Agent scenes: list and delete them

When: you want to see the scenes speakers have saved, or delete one. A speaker cannot delete a scene, nor
replace one of a room its key cannot read; you delete them here.

With `agent_scenes: {max_scenes: 20}` in `policy.yaml`, a speaker can be told "save this as date night".

- It asks "Shall I save the Lounge as date night?", and on a yes keeps how the lights of that room look.
- "Date night", said later, sets them so again, under every rule a light is under when it is told directly
  (`docs/CONTRACTS.md` section 3.1).
- The scenes are this server's own, in `agent_scenes.json` of `data_dir`. Home Assistant never sees one, and
  no Home Assistant scene, script or automation is created.
- Without the key there are none, and the two tools are not listed.

Both commands are offline, as `insights` is (section 7). They read the file of the REAL data directory as the
service's user, take no key, and work with the server stopped. They do not go through the `haso` function of
section 1, whose data directory is a throw-away.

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
**Never as plain root:** a scenes file root wrote is one the server cannot read. `scenes delete` and
`keys give-back` refuse that and say which user to run them as. Section 3 says how to hand a file back with
`chown`.

How to tell it worked:

- The running server notices a deletion within 5 seconds. From then on the scene is not run, not named to a
  model, and not spelt by a speaker's speech to text.
- The log says `scenes.loaded`, with how many are left.
- Every deletion is a `scene / deleted` record in the server's audit trail, by the scene's id. Every save is
  a `scene / saved` or `replaced` record, which names the speaker:

  ```sh
  sudo sh -c 'cat /var/lib/haso-mcp/audit*.jsonl' | jq -cR 'fromjson? | select(.kind == "scene")'
  ```

A scene's NAME is in no audit record and no log line: it is somebody's words, kept in the scenes file alone.
Whoever can run the commands above, the service's user and root, can read every name.

**Something is wrong.** `scenes list` exits 2, or the log says `scenes.store.failed`: the file cannot be
read or written.

- `error_type` `SceneStoreError` with `operation` `load`: the file is no scenes file (damaged, or edited by
  hand). The server keeps the scenes it had, and saves nothing new until it is repaired. Move it aside
  (`agent_scenes.json.bad`) to start with none.
- `operation` `put`: a save failed. The cause is the disk (section 3 has the checks), or a hung one
  (`TimeoutError`).
- A speaker says "I can't keep any more scenes. Delete one first." when `max_scenes` are kept. Delete one
  here, or raise the number and restart.

## 14. A note on a phone

When: you want a speaker to handle "Send Alice a note: dinner is at seven", or "Send Ben directions to the
Old Mill".

`send_to_phone` puts a short note on the phone of one of the people household.yaml lists, through the
Home Assistant Companion app on that phone. With a destination, a tap on the note opens directions to it in
Apple Maps or Google Maps, from wherever the phone is. Without the `phones` key the tool is not listed.

1. **Install the Companion app** on the phone, sign it in to this Home Assistant, and allow its
   notifications. Home Assistant then has a notify action for the phone, `notify.mobile_app_<device>`.
2. **Find the action's name.** In the GUI: Settings -> Tools -> Actions, type `notify.mobile_app`, and pick
   the phone's. Send it a test message from there: if that does not arrive, nothing this server sends will.
3. **Name the person in `household.yaml`** (section 6 sets that file up), and restart.
   - `name` is what a person says ("send it to Alice"). Each name once, ignoring case; at most eight.
   - `notify` is the action WITHOUT `notify.`: `mobile_app_`, then lower-case letters, digits and `_`.
     With any other action the server does not start: `notify` on its own would reach every phone, and
     another notifier is not a phone.
   - `maps` is `apple` (the default) or `google`: the app a destination opens in.

   ```yaml
   phones:
     people:
       - {name: Alice, notify: mobile_app_alice_phone}
       - {name: Ben, notify: mobile_app_ben_phone, maps: google}
   ```

4. **Give the node's key the scope** `household:write`.
5. **Check it** with `haso /opt/haso-mcp/bin/haso-mcp lint`: it reports (exit 1) a `notify` that Home Assistant
   has no action for, and sends nothing. Then ask the node to send each person a note, because an action that is
   there may still be another person's phone. With a wrong `notify` the tool answers "The house isn't answering
   right now.", and the log has `ha.request.failed` with `error_code=not_found`.

**What to expect.**

- The note leaves the house: Home Assistant hands it to Apple's or Google's push service, which delivers it
  to the phone. Keep out of it what must not leave.
- Home Assistant's push relay delivers at most 500 notifications a day to each phone, those of your own
  automations included. Critical alerts do not count, and the count starts again at midnight UTC. Past it
  the phone gets nothing more that day, and Home Assistant only logs the relay's refusal, so the server
  still answers "Sent to Alice's phone.". Six notes a minute use up a phone's day in under an hour and a
  half: suspend a key you think stolen (section 2).
- The server writes the link itself, from the destination alone: `https://maps.apple.com/directions?...` or
  `https://www.google.com/maps/dir/?api=1&...`. A tap opens nothing else. A web address in the words is
  refused, but not one spelt out ("bank dot example"): treat such a note as anybody's text. No start is ever
  sent: the maps app starts from where the phone is.
- A second note with directions to the same place replaces the first on that phone instead of adding one.
- A tap on the note opens the link. The server sends it twice, as `url` for the iPhone app and as
  `clickAction` for the Android app, because each app reads only its own (UNVERIFIED: `README.md`
  "Status").
- It is a household write: six a minute with the others, refused in a conversation that has read
  untrusted content, and audited. Neither the audit record nor any log line holds the words, the
  destination, the person or the phone: the audit trail shows THAT a note went, not to whom.
- A note too long for a phone is refused whole ("That's too long to send to a phone."), never cut.
- A note whose first word holds `_`, or is `TTS`, is refused: the Android app reads such a message as a
  command to the phone. So is one holding `{{`, `{%` or `{#`: a Home Assistant older than 2024.10 runs
  such text as a template, which can read any entity in the house.
- A note that holds a web address or an e-mail address is refused ("I can't put a web address on a phone."),
  whoever asked for it: the server cannot tell the household's words from a stranger's. "Buy milk.Thanks",
  with no space behind the full stop, looks like one too. Say it again as two sentences.
- A send that timed out may still arrive. Nothing sends it again.

## 15. Anything else

- `docs/TELEMETRY.md` section 3 lists the events worth an alert, and why.
- `docs/MAINTAINING.md` section 3 says which log events, spans and metrics to read first for each symptom.
