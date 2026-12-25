# Security model, on one page

This page is for anyone deciding whether to trust haso-mcp with a house, or reviewing it. It says what
the server protects, against whom, how, and what it does not protect. The full table is in
[`docs/ARCHITECTURE.md` section 12](ARCHITECTURE.md#12-threat-model-in-brief); the wire rules are in
[`docs/CONTRACTS.md`](CONTRACTS.md).

## The one assumption

A client can be **wrong** or **hostile**.

- Wrong: a language model that read a poisoned web page, misheard a sentence, or simply made a mistake.
- Hostile: a stolen voice node, a copied key, or a person with a shell on the machine.

The server is built so that either can do only bounded harm. It never trusts what a client says about
itself. It decides on what a request RESOLVES to in the house, and it gathers its own evidence.

## What sits where

```
voice node / operator tool ──(own key)──► haso-mcp ──(the only HA token)──► Home Assistant
        same machine, loopback only            decides, confirms, audits
```

- Every client has its **own key**. The server stores only a hash of it. Revoking a client is deleting
  one entry of `clients.yaml`; the server notices within seconds.
- Only the server holds the **Home Assistant token**. No client ever sees it.
- The server listens on **127.0.0.1 only**. It refuses any other bind address and any request that came
  through a proxy. There is no remote access and none is planned.

## The three tiers

Every action lands in exactly one tier, chosen by the policy engine from the entities it resolves to.

| Tier | Examples | What it takes |
|---|---|---|
| **KEY_ALONE** | lights in the client's own room; a scene the owner has read; volume inside a clamp | the key |
| **WITNESS** | another room; a blind; the vacuum; more things than the key-alone cap | a press of a physical button the server watches itself |
| **NEVER** | locks, alarm panels, garage doors, cameras, sirens, valves, automations | nothing works: refused for every client |

- The engine is the only code that can mint an approval. A client's own "yes" never opens WITNESS.
- NEVER is checked twice: once in the policy engine, and again in the lowest layer before the call to
  Home Assistant (`VoiceHa`).
- Changes can only use a frozen table of nineteen (domain, service) pairs. No call data can widen it.
- What each key can do with no button is a generated list (`haso-mcp reach`). Reading that list is the
  acceptance test of a configuration.

## Who the server defends against

**A manipulated language model** on an honest node.
- The node marks a conversation **tainted** once it has read outside text. The server mirrors the taint
  and refuses to act in that conversation.
- A claim from the client can only raise a tier, never lower it.
- Whatever the model asks for, it reaches only its key's scope.

**A stolen node or key.**
- It is bounded to KEY_ALONE: its own room plus a named shared set, a small number of entities per
  request, reversible services, values inside the owner's clamps, under a rate limit.
- Anything wider needs the button, which the key cannot press. A challenge is bound to one request,
  single use, and expires.
- A live button challenge can only be replaced by the same conversation, so a copied key cannot take a
  press a person was asked for.
- It cannot probe what exists: an entity out of its scope gets the same answer, byte for byte, as one
  that does not exist. Scope is checked before size, so a padded group cannot tell either.

**A network attacker without a key.**
- Loopback only. A gate in front of all protocol parsing drops oversized and proxied requests, pins the
  `Host` header and slows down requests without a valid key.
- Keys are compared in constant time. Every 401 and 403 is audited.

**Text from the household mount** (a calendar entry, a note, an email, a shared list).
- Everything it returns is marked `untrusted: true`.
- A successful read taints the conversation on the server's side. A read that carries no conversation
  id is refused, because there would be nothing to taint.
- A tainted conversation cannot write either, so a poisoned entry cannot have itself sent to a phone
  or said aloud in another room. `send_to_phone` reaches only the people household.yaml lists, and the
  server writes any link it carries, to Apple Maps or Google Maps: a model cannot put a link of its own
  on a phone, because words, a title or a place that hold a web address are refused. An address spelt out
  ("bank dot example") is not found. `say_in_room` starts only the ONE script household.yaml names, in a room it lists.

**A manipulated operator tool.**
- The operator mount is a separate server with its own tool list. It is read-only and has no path to
  the code that acts.
- What it returns passes an attribute allow-list and redaction. What people said is served as a digest
  unless the key also holds `operator:transcripts`.

**A forged confirmation.**
- Evidence must be a local-origin press on the one `binary_sensor` pinned to that client, debounced,
  seen after the challenge was issued, and confirmed against live state. A client cannot send it.

**A television, a visitor, a replayed clip.**
- A turn with no wake word, or with media playing, needs a spoken or pressed "yes" even for KEY_ALONE.

## What is written down

Every call of a tool the key holds is audited in `audit.jsonl`, and so is every refused request. A call of a
tool the key does NOT hold reaches nothing and is a line of the log only (`tool.call.denied`, with the client).
The decision is written **before** anything runs; if the audit cannot be written, nothing runs. `/metrics` names no client and counts no confirmation, because it
answers any process on the machine. Logs carry no entity ids and no words anyone said.

## What it does not protect

These are stated, not hidden:

- A person who does not listen to the prompt can be talked into pressing the button for the wrong
  request. This is why WITNESS still has caps.
- Occupancy can be inferred from the states a key may read.
- The digest of a sentence is an unsalted SHA-256. An operator key without `operator:transcripts` can
  still confirm a short, guessable sentence by guessing it.
- Device names reach a node's speech-to-text as hints. Anyone who can rename a device can write a
  name; the node must treat names as words to spell, never as instructions.
- A Home Assistant administrator can change what this server sees.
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
- `tests/e2e/test_red_team.py` runs the attacks above against the real server in memory.
- `tests/integration_core/golden/key_alone_reach.txt` is the reviewed list of what a key can do alone.
- [`docs/ARCHITECTURE.md` section 12](ARCHITECTURE.md#12-threat-model-in-brief) has the full threat table.

To report a problem privately, see [`SECURITY.md`](../SECURITY.md).
