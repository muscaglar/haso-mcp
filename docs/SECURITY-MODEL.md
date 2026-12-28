# Security model, in short

This page is for anyone deciding whether to trust haso-mcp with a house, or reviewing it. It says what
the server protects, against whom, how, and what it does not protect. The full table is in
[`docs/ARCHITECTURE.md` section 12](ARCHITECTURE.md#12-threat-model-in-brief); the wire rules are in
[`docs/CONTRACTS.md`](CONTRACTS.md).

## The one assumption

A client can be **wrong** or **hostile**.

- Wrong: a language model that read a poisoned web page, misheard a sentence, or simply made a mistake.
- Hostile: a stolen voice node, a copied key, a person with a shell on the machine, or whoever holds a phone
  that is not theirs.

The server is built so that either can do only bounded harm. It never trusts what a client says about
itself. It decides on what a request RESOLVES to in the house, and it gathers its own evidence.

## What sits where

```
a speaker in a room ───────────────────────────┐
a phone ─► the owner's door ─► Home Assistant ─┤
    ┌──────────────────────────────────────────┘
    ▼
voice node / operator tool ──(own key)──► haso-mcp ──(the only HA token)──► Home Assistant
        same machine, loopback only            decides, confirms, audits
```

A request may come from an authorised device of a named person, through a node on the server's own machine.
The server itself listens on loopback only, has no TLS, and refuses a request that carries one of the three
headers by which it knows a proxy or a tunnel.

- Every client has its **own key**. The server stores only a hash of it. Revoking a client is deleting its
  whole entry of `clients.yaml`, or adding `suspended: true` to it; the server notices within seconds. A file
  with a mistake in it changes nothing: the old file, and the old key, stay in force. Look for `keys.loaded`
  in the log, never `keys.load.failed`.
- Only the server holds the **Home Assistant token**. No client ever sees it.
- The server binds a **loopback address** or does not start, and answers 403 to a request with
  `CF-Connecting-IP`, `Cf-Ray` or `X-Forwarded-For`, a valid key or not. No setting changes either.

## A request from somewhere else

A person may ask from a phone what they may ask from a room, their notes included. Three things have to say
yes, and only the last is this server: the **door** the owner put in front of Home Assistant (a VPN, or a tunnel
that asks each device for a client certificate of its own), the **node** Home Assistant hands the words to (it
knows who is signed in, and holds a key for that person), and **this server**, which sees a key and nothing else
([`docs/ARCHITECTURE.md` section 11](ARCHITECTURE.md#11-scope-of-v01-and-the-roadmap)). For the owner, and for
whoever writes such a node:

- **Give each person's devices an entry of their own** in `clients.yaml`. The server cannot tell a phone from a
  room. Two people on one key, or a phone on the speaker's, are one client: one reach, one name in the audit
  trail, one entry to suspend.
- **A turn from a phone is a turn with no wake word**, and a node says so (`wake_word: false`). With
  `soft_confirm.when_no_wake_word` in `policy.yaml`, the default, the server then asks before a key-alone
  action of the house, a routine included. With that switched off, a routine without an `ask` of its own runs
  at once, unless the phone's own entry says `confirm: routines`: then every routine asks first, whatever
  `policy.yaml` says.
- **What goes through the household mount is asked about only for a client with `confirm: always`**: a note, a
  list item, a line sent to a phone or said aloud in a room. No setting of `policy.yaml` asks there. A node that
  wants a question without that key asks it itself.

An operator tool on a laptop reaches the read-only mount through SSH, which ends on this machine's loopback
too: it takes a login on the machine AND the key.

## The three tiers

Every action lands in exactly one tier, chosen by the policy engine from the entities it resolves to.

| Tier | Examples | What it takes |
|---|---|---|
| **KEY_ALONE** | lights in the client's own room; a scene the owner has read; volume inside a clamp | the key |
| **WITNESS** | another room; a blind; the vacuum; more things than the key-alone cap (but see below) | a press of a physical button the server watches itself |
| **NEVER** | locks, alarm panels, garage doors, cameras, sirens, valves, automations | nothing works: refused for every client, except through a script the owner listed himself in `policy.yaml` or `household.yaml`, or a scene listed there that does not say what it sets (the server judges the script, not what it does) |

- The engine is the only code that can mint an approval. A client's own "yes" never opens what is WITNESS for
  what it IS.
- When only the NUMBER of things is over the key-alone cap (6) and the client has no button set up, the server
  asks, and that client's own yes is enough, up to `witness_max_entities` (12).
  `limits.many_without_witness: refuse` in `policy.yaml` closes this.
- NEVER is checked twice: once in the policy engine, and again in the lowest layer before the call to
  Home Assistant (`VoiceHa`). One part is checked once, by the engine: a label or a `never` entry on a GROUP, or
  on a member of a group of switches that is shown as one light. The lowest layer is told only what is called.
- Actuation can only use a frozen table of nineteen (domain, service) pairs. No call data can widen it. Beside
  it the household mount has four fixed writes to Home Assistant: add a to-do item, tick one off, push to a
  listed phone, start the one speech script.
- What each key can MOVE with no button is a generated list (`haso-mcp reach`). Beside it read the entry's
  `scopes`: `household:read` and `household:write` (notes, lists, phones, speech), what `house:read` shows,
  and `save_scene`. A routine's line does not say what its script does. Reading both is the acceptance test of
  a configuration.

## Who the server defends against

**A manipulated model** on an honest node.
- The node marks a conversation **tainted** once it has read outside text. The server mirrors the taint and
  refuses to act in that conversation, except on a sentence sent through `handle_utterance` that the node says
  followed a wake word. So a client must never offer that tool to its model.
- A claim from the client never lowers a tier. The claim of a wake word does spare the soft "yes". It is
  believed: true from an honest node, free to a stolen key, which stays bound to its key-alone reach.
- Whatever the model asks for, it reaches only its key's scope.

**A compromised node or a stolen key.**
- It is bounded to KEY_ALONE: the areas its `key_alone` lists (its own room if you keep it so; `areas: all` is
  the whole house) plus a named shared set, a small number of entities per request, reversible services,
  values inside the owner's clamps, under a rate limit. It also runs every key-alone routine its entry does
  not leave out, with whatever the script does.
- Anything wider needs the button, which the key cannot press. A challenge is bound to one request,
  single use, and expires.
- A routine is bounded by no room. `routines` in the client's entry lists the only ones there are for it, or
  says `none`; any other is answered as one that does not exist. `confirm` there has the client asked before
  its routines, or before everything. That stops a request nobody meant. It does not stop a thief, or the
  finder of a phone that holds the key, who answers the question too.
- A live button challenge can only be replaced by the same conversation, so a copied key cannot take a
  press a person was asked for.
- It cannot probe what exists: an entity out of its scope gets the same answer, byte for byte, as one
  that does not exist. Scope is checked before size, so a padded group cannot tell either.
- A node that serves several people holds a key for each, so a stolen one is all of them: delete every entry
  whose key it held.

**A lost phone.** It is authorised and signed in: whoever holds it is its owner, in up to three places. It may not
even have to be unlocked, since a phone can offer its assistant and shortcuts on the lock screen.
- In **Home Assistant itself**, with all that login can do there, locks included. This server cannot prevent
  that, so it is closed FIRST. The steps:
  [`docs/RUNBOOK.md` section 2](RUNBOOK.md#a-phone-was-lost-or-a-login-was-stolen).
- In **Apple Home**, where Home Assistant publishes the house to it (its HomeKit Bridge). That way in asks for no
  login of Home Assistant, so neither a new password nor an ended session closes it. The same steps do.
- **Here**, as that person's client, notes and calendar included. It answers its own questions: a question guards
  against a mishearing, not against a thief. NEVER is refused, and the clamps, caps and rate limit apply. Without
  a `witness` in its entry, a yes opens nothing of the WITNESS tier but what only the number put there
  (`many_without_witness`, above).
- `suspended: true` on that entry stops what it asks here within seconds, if the file loads, and nobody else goes
  silent. What others send TO the phone still arrives, a `send_to_phone` note too, until its entry in Home
  Assistant is deleted or household.yaml no longer lists it.

**A stolen login** of Home Assistant, on a device nobody authorised.
- From outside, a door that authorises devices stops it. Behind a door that does not, and on the home network,
  it is worth a lost phone, there and here. This server has no part in that and sees no login.
- It can leave a phone of its own behind, an entry of Home Assistant's Mobile App that takes no sign-in, and that
  gets a person's notes when it has the name of their phone. A new password and ended sessions do not close
  that; deleting the entry does (the same steps).

**A compromised Home Assistant.**
- It is given no key of this server, and no way to its policy, its key hashes or its audit trail. That is true
  of `standalone` mode; the files of a Home Assistant app are within reach of Home Assistant's administrators.
- It already controls the house, so there is no house left to defend from it. What it says about the house
  can no longer be trusted either: see "What it does not protect".

**A stranger's voice** at a node.
- To this server the turn is worth the key it came with. A careful node answers a voice it does not know with a
  narrower one, or with no house at all; no voice ever opens more, because a recording could fool the node.

**A guest key**, which a node uses for people nobody vouches for.
- It reaches what its entry lists. Without the household scopes it sees no tool of the calendar, the notes, the
  lists or the phones. With `domains: [light, media_player]` a thermostat is as absent to it as a made-up name.
- Its areas and domains do NOT bound a routine marked `key_alone`: write `routines: none` in its entry, and there
  is none for it. Otherwise `haso-mcp reach` prints each one it can run: read that list first. Nor do they bound
  what any key with `house:read` may read (the weather, the location, the owner's `quirks_file`).
- With `agent_scenes` in policy.yaml it can replace, for good, a scene a resident kept, where it reaches the
  lights. So a node should not offer `save_scene` in a guest's turn.
- It bounds a voice, not a thief. The node that holds the guest key holds the wider ones too.

**A network attacker** without a key.
- Loopback only. A gate in front of all protocol parsing drops oversized and proxied requests and any method
  but POST on a mount, pins the `Host` header and slows down requests without a valid key.
- Keys are compared in constant time. Every 401 and 403 about a key is audited. What the gate turns away for a
  header, a `Host`, its method or its size is only in the log, as `http.gate.refused`: look there for a tunnel
  led here by mistake.

**Text that arrives through the household mount** (a calendar entry, a note, an email, a shared list).
- Every successful read is marked `untrusted: true`.
- A successful read taints the conversation on the server's side. A read that carries no conversation
  id is refused, because there would be nothing to taint.
- A tainted conversation cannot write either, so a poisoned entry cannot have itself sent to a phone
  or said aloud in another room. `send_to_phone` reaches only the people household.yaml lists, and the
  server writes any link it carries, to Apple Maps or Google Maps: a model cannot put a link of its own
  on a phone, because words, a title or a place that hold a web address are refused. Two kinds are not found:
  one spelt out ("bank dot example"), and one in Chinese or Japanese characters behind their own full stop,
  which nothing tells from two sentences. A telephone number is no web address.
  `say_in_room` starts only the ONE script household.yaml names, in a room it lists.

**A manipulated operator agent.**
- The operator mount is a separate server with its own tool list. It is read-only and has no path to
  the code that acts.
- What it returns passes an attribute allow-list and redaction. What people said is served as a digest
  unless the key also holds `operator:transcripts`.
- The states of people, trackers, zones and alarm panels are withheld. So are those of the platforms
  `mobile_app` (a phone) and `bermuda` (which room it is in), and of anything labelled `haso_private`. Any other
  sensor that says where people are, or what they said, is served until it wears that label
  (`examples/home-assistant/labels.md`).

**Forged confirmation.**
- Evidence must be a local-origin press on the one `binary_sensor` pinned to that client, debounced,
  seen after the challenge was issued, and confirmed against live state. A client cannot send it.

**A television, a replayed clip.**
- A turn with no wake word needs a spoken or pressed "yes" even for KEY_ALONE, unless policy.yaml's
  `soft_confirm` switches that off. It rests on the node's word: the server cannot hear the room, and a stolen
  key simply claims a wake word.
- A turn over playing media gets the same question only when the node SAYS that media is playing. The voice
  node does not say so yet, so a television that says the wake word is asked nothing.

**A bug in this server.**
- The frozen service table and the second NEVER check stand behind the policy engine, and only the engine can
  mint an approval. A small set of dependencies, no language model and no fetch tool leave less to go wrong.

## What is written down

Every call of a tool the key holds is audited in `audit.jsonl` when it ends, a successful `node_hello` or
outbox poll excepted, and so is every request refused for its key. A call of a tool the key does NOT hold
reaches nothing and is a line of the log only (`tool.call.denied`, with the client). Of a call whose client
hangs up in the middle the decision and what ran are kept, but of a household write nothing more than the
question, if one was asked: the note may be written or sent all the same. The decision on every ACTUATION is
written **before** it runs; if the audit cannot be written, it does not run. A household write (a note, a list
item, a push, a spoken sentence) is recorded after it ran, and a failed audit does not stop it. `/metrics`
names no client and counts no confirmation, because it answers any process on the machine. Logs carry no
entity ids and no words anyone said.

## What it does not protect

These are stated, not hidden:

- A person who does not listen to the prompt can be talked into pressing the button for the wrong
  request. This is why WITNESS still has caps.
- Occupancy can be inferred from the states a key may read.
- The digest of a sentence is an unsalted SHA-256. An operator key without `operator:transcripts` can
  still confirm a short, guessable sentence by guessing it.
- Device names reach a node's speech-to-text as hints. Anyone who can rename a device can write a
  name; the node must treat names as words to spell, never as instructions.
- In `supervisor` mode (a Home Assistant app) the server's own token is an administrator's, and no setting makes
  it less. Whoever takes this server over then has all of Home Assistant, its users and settings too, and the
  app's own options with the secrets in them.
- A Home Assistant administrator, or whoever took Home Assistant over, can change what this server sees: a
  state, a name, a press of the button that nobody made. Where a node serves devices through Home Assistant,
  they can also ask as any of its people, and so read what those people's keys read, notes included, and say
  yes to the question a `confirm` asks.
- The server believes the node about WHO asks, because the node picks the key. A phone in the wrong hands, or
  a node that mixes two people up, looks exactly like the person whose key it is.
- The gate sees a proxy or a tunnel by three headers. A forwarder on this machine that adds none of them (only
  `Forwarded`, `X-Real-IP` or `Via`, say), and hands on a local `Host`, looks like any local client. A key is
  still needed, but never point a tunnel, a proxy or a port forward at this server: the owner's door leads to
  Home Assistant.
- A note `send_to_phone` sends leaves the house: Home Assistant hands it to Apple's or Google's push
  service. A stolen key with `household:write` can put its own words on a listed person's phone, six
  writes a minute, and they look like the household's own.
- Home Assistant's push relay delivers at most 500 notifications a day to each phone, and the count
  starts again at midnight UTC. At six writes a minute, a stolen key or a client stuck in a loop uses up
  a phone's day in under an hour and a half. The phone then gets none of the house's other
  notifications until midnight UTC, critical alerts aside. Home Assistant only logs the relay's
  refusal, so the server still answers that the note was sent.
- A stolen key with `household:write` can have the owner's speech script say its own words in a room
  household.yaml lists, within the same six writes a minute. Whatever the script does, such a key can
  have it done, so the script should do nothing but speak.
- A sentence said in another room can wake the voice node there, and what follows the wake word is then a
  command in a new conversation. household.yaml's `speech.never_say` refuses a line with a wake word in it.
  It is empty unless the owner fills it in, and it does not know a word that only sounds the same.
- With `reads_taint: false` in household.yaml, the owner's choice, a household read taints nothing.
  What a calendar, a note, an email or a shared list says can then steer a model that goes on to act,
  or to write, send or say something, within the key's reach and tiers.
- With `ws://` to Home Assistant on another machine, the token crosses the network unencrypted. The
  server refuses to start like that unless `ha_allow_cleartext` is set, and then warns at every start.
- Nobody outside the project has reviewed the code for security yet.

## How to check it yourself

- `uv run haso-mcp-demo tour` shows each rule against a fictional house in a few seconds.
- `tests/e2e/test_red_team.py` runs the attacks above against the real server in memory, and
  `tests/e2e/test_devices_and_guests.py` the lost phone, the guest key and the tunnel, with what each can still
  do.
- `tests/release_docs/test_posture.py` holds the documents to the same words about who may ask, and those to the
  gate and the listener. It cannot judge a sentence it does not know.
- `tests/integration_core/golden/key_alone_reach.txt` is the reviewed list of what a key can do alone.
- [`docs/ARCHITECTURE.md` section 12](ARCHITECTURE.md#12-threat-model-in-brief) has the full threat table.

To report a problem privately, see [`SECURITY.md`](../SECURITY.md).
