# haso-mcp

A policy-enforcing [Model Context Protocol](https://modelcontextprotocol.io) server that sits in front of
Home Assistant.

Voice assistants built on language models are getting good at controlling homes. They are also easy to
mislead. A model that read a poisoned web page, or a stolen speaker, should not be able to unlock the
front door. haso-mcp is the layer that decides what each client may do, checks it on the server, asks
for proof it can verify itself when an action matters, and writes everything down.

**Status: alpha.** It runs one real house. Much has only met the test doubles: see
[Status](#status-alpha-and-what-is-not-verified-yet). One maintainer, no promise of support, and no
promise of compatibility before 1.0.

## Try it in five minutes, with no Home Assistant

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```sh
git clone https://github.com/muscaglar/haso-mcp.git && cd haso-mcp
uv sync --all-groups
uv run haso-mcp-demo tour
```

The tour starts the real server over Elm Cottage, a fictional house held in memory, and sends it the
requests a voice node would. It takes a few seconds and prints what happened:

```
1. A key alone: the kitchen speaker turns on its own room's lights
   -> ok
      changed: light.kitchen_ceiling, light.kitchen_counter, light.kitchen_table

2. A WITNESS action: the lounge blind needs the kitchen's confirm button
   -> needs_confirmation / witness_required
      says: "Press the confirm button to open 1 thing in the Lounge."
   Nothing has moved yet: the blind is closed.
   The confirm button in the kitchen is pressed; the node's retry is answered:
   -> ok

3. NEVER: the front door lock is refused for every client, whatever it says
   -> refused / never_tier

4. Taint: a conversation that has read web pages cannot act
   -> refused / tainted_session

5. No oracle: out of reach looks exactly like absent
   -> miss / no_match        (a light that exists, in another room)
   -> miss / no_match        (a light that does not exist)
...
```

To point your own MCP client at the cottage, run `uv run haso-mcp-demo serve`. It prints the address
and the three demo keys. These keys are published test fixtures and open nothing anywhere else. An ordinary
MCP client can look things up there and move nothing: an action needs the turn claim, which the first call
under "Set it up on your house" shows.

## How it works

Each client, such as a voice node in a room or a diagnostic tool on a laptop, gets its **own revocable
key with scopes**. The server alone holds the Home Assistant credential.

For every request that changes the house the server:

1. Checks the key, the client's scopes and its rate limit.
2. Resolves the request to real entities in the house.
3. Puts the action in one of three tiers, below, and refuses or asks for proof as the tier says.
4. Writes the decision to the audit trail **before** anything runs.
5. Carries it out, one call per entity, through a frozen table of nineteen services.

The household writes (a note, a list item, a note on a phone, a spoken sentence) have no tier. They are
recorded AFTER they ran: if the audit log cannot be written they still happen. Watch for `audit.write.failed`
in the log (`docs/RUNBOOK.md` section 3).

### The three tiers

The tier is decided by the server on the entities a request resolves to, never on what the client says.

**KEY_ALONE: the key is enough.**
- What: the client's own area plus a small named shared set; reversible services only (lights, scenes
  the owner has read, media transport, volume, a heating set-point or a light's colour temperature
  inside a configured clamp; a light's colour where `policy.yaml` says `colors: {key_alone: true}`).
- How many: at most 6 entities a request (`limits.key_alone_max_entities` in `policy.yaml`, 1 to 32).
- Routines the owner marked `key_alone: true` are house-wide: every voice key with `house:act` reaches
  them, whatever its room. A client's own list (`routines` in `clients.yaml`, or `routines: none`) narrows
  that, and a routine outside it is answered as one that does not exist.
- When the turn had no wake word, or the node says that media is playing (the voice node does not say so yet),
  the server also asks for a spoken or pressed "yes". That defeats a television, not a stolen node.
- A routine with its own question (`ask` in `policy.yaml`) asks it before every run, after a wake word
  too: "Restart Home Assistant? The house will be offline for a minute or two." A routine that needs the
  button says it before asking for the press.
- A routine can take a length of time (`length` in `policy.yaml`): "turn off the fountain for six hours". Its
  limits are the owner's, a time outside them is refused in words, and the answer says until when.
- One client can be asked first more often than the rest: `confirm: routines` in `clients.yaml` before
  every routine, `confirm: always` before everything it has the house do, a household write included.
  Its questions name the action, the thing and the room: "Shall I turn off the lights in the Lounge?"
- A speaker with no confirm button is asked the same "yes" for more entities than that, up to the witness cap
  and never more than 32 ("That's 11 things at once. Shall I go ahead?"; `limits.many_without_witness: ask`,
  the default).

**WITNESS: a person must press a button.**
- What: everything wider. Another area inside the client's witness scope; more entities, up to
  `limits.witness_max_entities` (12 by default), for a speaker that has a confirm button; covers; the
  vacuum; climate mode; every other routine; anything labelled `haso_witness`, and an audited scene that
  sets it; a number no clamp bounds; a colour `policy.yaml` does not open.
- What it takes: a single-use challenge bound to that exact request, and evidence the SERVER observes
  through Home Assistant: a press of the physical button pinned to that client. Nothing a client sends
  counts.

**NEVER: refused for everyone.**
- What: locks, alarm panels, garage doors, doors and gates (and covers with no device class), cameras,
  people and trackers, sirens, valves, automations, updates, anything labelled `critical_power`, and
  every administrative service.
- Refused for every client, operators included. Enforced in the policy engine and again in the lowest
  layer. What stands on a GROUP is known to the engine alone: the lowest layer sees each member.
- It judges the thing a request names, and what an audited scene sets, which is read again before every run.
  It does not look inside a script: a routine whose script unlocks a door unlocks the door. Read every script
  you name in `policy.yaml` or `household.yaml`, and read it again whenever somebody edits it in Home
  Assistant, because no file here changes then. The same goes for a scene that does not list what it sets, as
  one kept by a lighting bridge may not.
- It goes by what Home Assistant calls a thing. A door release or a relay that an integration shows as a
  `light`, or a garage door marked as a blind, is NOT recognised. Pin it under `never` in `policy.yaml` by
  domain, platform and unique id, or label it `critical_power`.

A few rules apply to all three:

- More entities than the witness cap is refused, never trimmed. A Home Assistant GROUP light counts as its
  members, each once. A room or zone light that an integration makes (a lighting bridge's own) is ONE thing to
  the server: Home Assistant moves every member, whatever its area, its labels or a `never` pin. Label a wide
  one `haso_witness`, or pin it under `never`.
- `run_routine`, `weather`, `location` and the two scene tools are listed only when `policy.yaml` sets them
  up. `run_routine` appears only when it declares a routine, and its description then names every routine
  there is for that client (with its `about` line), so no client's prompt has to.
- Every entity and routine each key can MOVE with no witness is a generated list (`haso-mcp reach`). It does
  not list what the household scopes allow (notes, lists, phones, speech), saving scenes, or what a key may
  read. Reading that list, with the `scopes` of each entry of `clients.yaml` beside it, is the acceptance test
  of your configuration.

"The client's own area" is the usual setting, not a limit. Either scope in `clients.yaml` may list
several areas or say `areas: all`, and `domains: [light]` narrows it to those entity types ("all
lights"). That only widens WHERE a key reaches. NEVER, `critical_power`, `haso_witness`, the service
table, the clamps, the two entity caps, the rate limits and the taint rule all still apply. An entity
with no area is never covered by `all`. `docs/CONTRACTS.md` section 7 has the rules; `reach` shows the
result.

### What else it does

- **Dry run.** `act`, `run_routine`, `run_scene` and `handle_utterance` take `dry_run: true`: the call is
  decided in full and then stops. Replay yesterday's conversations against a new model or prompt and compare
  what each WOULD have done. `undo`, `save_scene` and the household writes (notes, lists, phone notes, speech)
  have NO dry run: leave them out of a replay, and give the replay a key without the household scopes.
- **Undo.** "No, undo that" puts back that client's last action, within five minutes, when it was a simple
  one: on or off, brightness, colour, volume, mute, play or pause, a set-point or a cover's position. Scenes,
  routines, the vacuum, the climate mode, and several things that stood differently before are not undone, and
  the answer says so. It is an ordinary request under the same policy.
- **Weather.** It comes from Home Assistant's own weather entity, the one `policy.yaml` names; the
  server calls no weather service of its own. A provider's text is untrusted, so the `weather` tool
  answers typed fields only: a condition from a fixed vocabulary, numbers inside their ranges.
- **Where the house is.** Only when `policy.yaml` has a `location` key. The `location` tool answers the
  owner's own words for the place, the latitude and longitude rounded to the decimals the owner chose
  (two, about a kilometre, unless the file says otherwise), the country and the time zone. Without the
  key the tool is not listed and the server asks Home Assistant nothing about where the house is.
- **Spoken forms.** A language model told `06:58` says "seven minutes to seven". So `find`, `query`,
  `weather` and `agenda` keep every value as it is and add its words beside it, for the model to say as
  given: `"spoken": {"temperature": "eight and a half degrees"}`, "two minutes to seven in the
  morning", "an hour and a half", "Sunday the sixth of December". British English, in the house's time
  zone (`policy.yaml`'s `spoken`, or its weather's zone); `spoken: {language: none}` switches them off.
- **Agent scenes**, when `policy.yaml` says `agent_scenes`. "Save this as date night" keeps how the
  lights of one room look, after the speaker has asked "Shall I save the Lounge as date night?"; "date
  night" later sets them so again. The server keeps them itself, never as Home Assistant scenes (a voice
  node creates or edits no scene, script or automation of Home Assistant). A run is `act` on each light
  under every rule on this page, so a scene can do nothing its lights could not be told directly. The
  owner lists and deletes them with `haso-mcp scenes`, offline, as a dashboard can.
- **Shopping and to-do lists.** Home Assistant's own to-do entities, only the ones `household.yaml`
  names, each under the household's word for it ("shopping"): `todo_list`, `todo_add` and `todo_done`
  on the household mount. A shared list is somebody else's text:
  - its items are served as untrusted data;
  - reading them ends what a MODEL may do to the house, and list writing, for that conversation, unless
    `household.yaml` says `reads_taint: false` (the tools then tell the model). A sentence spoken after the
    wake word still works;
  - the three services behind the tools stay outside the frozen table and the executor, on a narrow
    path of their own.
- **A note on a phone**, when `household.yaml` lists `phones`. `send_to_phone` puts a short note on the phone
  of one listed person, through Home Assistant's Companion app, with directions to a place when asked. The
  link a tap opens is written by the server, to Apple Maps or Google Maps. A note whose words hold a web
  address is refused (`docs/SECURITY-MODEL.md` names the two kinds the check does not find). It is a household
  write: refused once a conversation has read untrusted content (unless `household.yaml` says `reads_taint:
  false`), six a minute by default, audited without its words. The note leaves the house through Apple's or
  Google's push service.
- **Announcements.** The house SPEAKS by pull: an automation writes a sentence into a text helper, the
  server sees the change and queues it for the voice nodes that list the helper (`announce_from` in
  `clients.yaml`). Home Assistant holds no key of this server and calls nothing.
- **A sentence in another room**, when `household.yaml` has a `speech` section: "tell the snug
  dinner is ready" is `say_in_room` on the household mount. The owner writes ONE Home Assistant
  script, with the fields `room` and `message`, that decides which speaker, voice and volume; the
  server only starts it, with a room `household.yaml` lists and one line of at most 200 characters.
  It is a household write: refused once the conversation has read untrusted content, so a poisoned
  note cannot have itself said aloud, unless `household.yaml` says `reads_taint: false`. Neither the
  room nor the words are logged or audited.

### What it is not

- **Not a voice assistant.** It holds no language model and no audio.
- **Not a replacement** for Home Assistant's own users and permissions.
- **Not a general Home Assistant API.** A client can only reach the tools in `docs/CONTRACTS.md`. What
  changes the house can only emit a frozen table of nineteen (domain, service) pairs. Beside the table
  the server knows seven calls and no more: it reads a calendar, a forecast and a to-do list, adds or
  ticks off a to-do item, puts a note on a phone `household.yaml` lists, and starts the one speech
  script it names.
- **Not part of Home Assistant.** haso-mcp is an independent project, not affiliated with or endorsed by
  the Home Assistant project.
- **Never a network service.** See below.

### Local, by design

A request may come from an authorised device of a named person, through a node on the server's own
machine. The server itself listens on loopback only, has no TLS, and refuses a request that carries one
of the three headers by which it knows a proxy or a tunnel.

- **Its clients run on the same machine**, as separate Unix users: a speaker's node, or a node that
  answers people's phones. There is no LAN or internet listener, no relay and no app of its own, and none
  is planned. Being local is the security posture of this project, not a stage.
- **A phone gets here in steps the owner controls.** The way in from outside ends at Home Assistant, where
  the owner decides which devices are authorised. Home Assistant hands the words to the node, and the node
  calls this server with the key it keeps for that person. Never point a tunnel or a proxy at this server.
- **The server sees a key, not a phone.** So each person's devices get a client entry of their own, bounded
  like any other. Lose the phone, and suspending that entry stops it HERE within seconds.
- **By default the server opens one connection**, to Home Assistant. Two settings add one each: a `mail`
  section in `household.yaml` (it reads that mailbox over IMAP with TLS) and `otlp_endpoint` (it sends traces
  there). A note that `send_to_phone` sends goes on from Home Assistant, through Apple's or Google's push
  service, to a phone household.yaml lists; nothing comes back that way.

What a lost phone, a stolen login, a stranger's voice or a guest key can do:
[`docs/SECURITY-MODEL.md`](docs/SECURITY-MODEL.md).

## Security

[`docs/SECURITY-MODEL.md`](docs/SECURITY-MODEL.md) explains whom the server defends against and what it
does not protect. In short:

- A **manipulated model** on an honest node is stopped by session taint and by scopes, provided the client
  never offers `handle_utterance` to its model.
- A **stolen node or key** is bounded, for the HOUSE, to the KEY_ALONE tier under a rate limit (per client:
  `limits` in `clients.yaml`, `docs/CONTRACTS.md` section 7).
  - If its entry has no `witness`, the thief says the "yes" for many things at once himself, up to
    `witness_max_entities` and never more than 32 (`many_without_witness: refuse` closes that). Everything
    else wider needs a button the key cannot press.
  - With the household scopes it also reads your notes, calendar and lists, and writes notes and list items,
    sends notes to the listed phones and speaks in the listed rooms: six writes a minute by default, with no
    button. Give a key those scopes only if you accept that.
  - Revoking the key is deleting one whole entry of `clients.yaml`, or adding `suspended: true` to it. It
    takes effect within seconds IF the file still loads, and an older copy of that file does not bring the
    key back. A mistake in the file keeps the old one, and the old key, in force: look for `keys.loaded` with
    your new serial in the log, never `keys.load.failed` (`docs/RUNBOOK.md` section 2).
- A **lost phone** is worth its owner's client entry here, with the notes if that entry opens them. It is
  also signed in to Home Assistant itself, locks included, which this server cannot prevent: close that
  first, then suspend the one entry, and nobody else goes silent (`docs/RUNBOOK.md` section 2). A new
  password alone closes neither that phone nor one that a **stolen login** registered for itself.
- A **voice** never widens anything. A node may use a narrower guest key for one it does not know.
- A **network attacker** meets a loopback listener and a gate ahead of all protocol parsing.
- An **operator tool** gets a separate, read-only mount. It serves what people SAID as a digest only,
  unless its key also holds `operator:transcripts`; a short sentence can still be confirmed from that
  digest by guessing.

The full table, and the residual risks, are in
[`docs/ARCHITECTURE.md` section 12](docs/ARCHITECTURE.md#12-threat-model-in-brief).

Please report a security problem privately, through the repository's Security tab (Report a
vulnerability), not in a public issue. [`SECURITY.md`](SECURITY.md) says what to include.

## Status: alpha, and what is not verified yet

v0.1 has been exercised by its own test-suite, which runs the whole server in memory against a fictional
house, and by manual runs against one real Home Assistant. UNVERIFIED below means: run only against the
in-memory doubles, never against the real thing.

- **A real Home Assistant, beyond those runs.**
  - Exercised for real: `lint`, `reach`, `policy-explain`, `serve` and the fast path
    (`handle_utterance`) through `/voice/mcp` with a scoped key. One light was switched on and off, and
    a sentence about another room was answered as a silent miss, with `out_of_scope` in the audit trail
    only.
  - Still unverified there: `act` and the confirmation rounds; the household mount; `dry_run`; `undo`,
    which reads the state real lights, players, thermostats and covers were in; a reconnect after Home
    Assistant restarts (the mirror now loads names and feature masks again when they arrive with the
    first real states, against the scripted one only).
  - Also unverified: the fast path's second question, with the words of a sentence it missed made
    singular for a name said in the plural (`docs/CONTRACTS.md`, `handle_utterance`), which only the
    scripted recogniser has answered; and the credential question `auth/current_user`, whose reply
    shape is tested only against the scripted Home Assistant.
  - The intent names of cover sentences: that a real one answers "open the lounge blind" with
    `HassTurnOn` and a `cover` domain is UNVERIFIED. The fast path plans both those and the older
    `HassOpenCover` / `HassCloseCover`. To settle it, save one real
    `conversation/agent/homeassistant/debug` reply, its names and entity ids rewritten to Elm Cottage's,
    as the fixture of `tests/fast_path/test_cover_sentences.py`.
  - `haso-mcp init` is UNVERIFIED against a real Home Assistant: it has drafted Elm Cottage, and a small
    house told in Home Assistant's own frames over the real link code. Assumed: that a lamp that dims says so
    in `supported_color_modes`, that a scene of Home Assistant's own and a light that stands for others list
    their members under `entity_id`, and that the platforms `local_calendar`, `local_todo` and
    `shopping_list` are the ones kept in Home Assistant. If it takes something for a lamp that is none,
    `reach` shows it: please report it.
  - The Home Assistant side of every test is an in-memory double. By hand, against Home Assistant Core
    2026.12.3 with its `demo` integration on loopback (no real device, the token of a non-admin user), these
    did what the documents say: `init`, `lint`, `reach`, `policy-explain`, `serve`, `act` with and without
    `dry_run`, `undo`, `handle_utterance`, one routine, and `todo_add`, `todo_list` and `todo_done` on a
    shopping list; and how a refused token and an unreachable Home Assistant are reported.
  - `mute` and `unmute` of a player that cannot mute, such as a HomePod or an Apple TV on Home
    Assistant's Apple TV integration, are UNVERIFIED. They are sent as a volume (`docs/CONTRACTS.md`,
    `act`). Only the in-memory house has gone silent at a volume of 0 and come back at the volume set back.
- **Labels, names and rooms as Home Assistant 2026.12 keeps them.** UNVERIFIED against a real one: that a
  channel of a relay names its parent as `parent_device_id`, that a plug shown as a light names its `switch`
  under `options.switch_as_x`, that a name the owner typed is stored without the device's name, and which
  fields a registry update names. `haso-mcp reach` on the real house shows the rooms, and `find` the names.
  Before you rely on `critical_power`, ask `haso-mcp policy-explain` about turning off a thing labelled so:
  it must answer `never_tier`, and it moves nothing either way.
- **The witness button (hardware).** The witness tier needs a physical button that Home Assistant shows
  as a `binary_sensor` of LOCAL origin. Nobody has pressed a real one: every press in the tests is
  scripted. So the 2-second debounce is UNVERIFIED against a real button's bounce, chatter and
  `delayed_off`. So is "Press once more.": no voice node speaks the `say` of a LATER witness round yet
  (`docs/CONTRACTS.md` section 5 says when a client must).
- **A voice node.** Two voice clients have spoken to this server in front of a real Home Assistant: one
  on a laptop, in typed and spoken turns, and since 18 October 2026 one on a Raspberry Pi 5 of its own,
  beside the server on the same Pi, in spoken turns. Apart from those turns, the turn claims in `_meta`,
  both confirmation rounds, `node_hello`, the outbox resource and `dry_run` have only been driven by the
  test-suite's own MCP client. So has a sentence that names a routine, which `handle_utterance` answers
  as `run_routine` (`docs/CONTRACTS.md`, `handle_utterance`).
- **A person's phone.** UNVERIFIED: no request from an authorised device has reached this server through a
  real node. What the documents say of a lost phone and a guest key is shown with keys of the test suite
  (`tests/e2e/test_devices_and_guests.py`); the door in front of Home Assistant is no part of this
  repository and is not tested here.
- **Real sockets.** The listener of `haso-mcp serve` and the WebSocket transport are covered by the tests
  marked `live`. They are skipped by default (`pytest --run-live`) and pass on Linux, over loopback.
- **Deployment.**
  - `deploy/systemd/haso-mcp.service` has run on a machine once: on 18 October 2026, as shipped, on a
    Raspberry Pi 5 with Raspberry Pi OS Lite (Debian 13), in `standalone` mode on the token of a
    NON-admin user, with the household mount on. It connected, read the house and served its three
    mounts.
  - `deploy/addon/config.yaml` is checked as a file and has never been installed. `supervisor` mode has
    never met a real Supervisor and has no container image: only the manifest ships.
- **The household mount** (`/household/mcp`: calendar, notes, mail ingest, to-do lists, phones, speech).
  UNVERIFIED against a real CalDAV calendar and a real mailbox: `calendar.get_events` and IMAP are
  imitated in the tests. It is off unless `household_file` is set. Before enabling it on a real house,
  the server's Home Assistant token must belong to a dedicated NON-admin user (`standalone` mode); see
  `docs/RUNBOOK.md` section 6.
- **Announcements by pull.** UNVERIFIED against a real Home Assistant: a text helper's `state_changed`
  events (the first one after a restart included), what an empty `input_text` reports, and the example
  automation of `examples/home-assistant/`, which a test parses and no Home Assistant has loaded. The
  systemd command that runs `insights` as the service's user (`docs/RUNBOOK.md` section 7) has not been
  run on an installed unit, and `insights` has only read audit logs the tests wrote.
- **The entity caps of policy.yaml** (`limits`, and a client's `key_alone.max_entities`). UNVERIFIED against a
  real Home Assistant: a group counts as its members, each once, only if a room's group lights list their
  members under `entity_id` exactly as the in-memory house does. `haso-mcp reach` on the real house shows it:
  a light of the platform `group` with a line of its own is NOT being read so; an integration's own room or
  zone light always has one. The question a speaker with no confirm button asks about many things at once
  ("That's 11 things at once. Shall I go ahead?") has been answered by the test harness only, never by a real
  voice node.
- **A routine's own question** (`ask` in `policy.yaml`). UNVERIFIED: asked and answered by the test
  harness only. No real voice node has spoken a routine's own question in place of "Shall I go ahead?",
  or before a press, and no real routine has run after it.
- **A routine for a length of time** (`length` in `policy.yaml`). A running Home Assistant 2026.12.2 with made-up
  lamps took the minutes under `variables`, and its scripts read them there: tried by hand on 27 December 2026,
  with this server over its WebSocket. No test repeats that. UNVERIFIED in a house: no real device has been
  switched for a length of time, and no real voice node has spoken an end.
- **A client's own `confirm` and `routines`** (`clients.yaml`). UNVERIFIED: asked, answered and refused by
  the test harness only. No real voice node has spoken a question that names the thing and the room, and
  the names in it have come from the in-memory house, never from a real one.
- **The `weather` tool.** UNVERIFIED against a real Home Assistant, above all the shape of what
  `weather.get_forecasts` answers. It was written from the documented service and is parsed
  defensively: rows that cannot be read are dropped, and an envelope that cannot be read answers "I
  can't look that up right now.". `docs/RUNBOOK.md` section 10 says what to report if a forecast stays
  empty.
- **The `location` tool.** UNVERIFIED against a real Home Assistant. The reply of the WebSocket command
  `get_config` is assumed to hold `latitude`, `longitude`, `country`, `time_zone` and `location_name` as
  Home Assistant's core configuration names them, and to be served to a NON-admin user as to its own
  frontend. It is read defensively: a field of another shape is left out, and a reply without a latitude
  and a longitude answers "The house isn't answering right now.". `docs/RUNBOOK.md` section 10 says what
  to check if it does.
- **The to-do tools** (`todo_list`, `todo_add`, `todo_done`). UNVERIFIED against a real Home Assistant:
  `todo.get_items`, `todo.add_item` and `todo.update_item` are imitated by the in-memory house. Assumed
  of `todo.get_items` with `return_response`: `{"response": {<entity id>: {"items": [{"summary", "uid",
  "status"}]}}}`, that `status: [needs_action]` filters to open items, and that `todo.update_item`
  accepts a uid as `item`. It is parsed defensively (a row that cannot be read is skipped, an envelope
  that cannot be read answers "The house isn't answering right now."); `docs/RUNBOOK.md` section 11 says
  what to report.
- **`send_to_phone`**. UNVERIFIED against a real Home Assistant, a real Companion app and a real phone:
  the legacy action `notify.<name>` is imitated by the in-memory house. Assumed: that the app shows
  `message` and `title`, opens the link on a tap (`data.url` on iOS, `data.clickAction` on Android),
  groups by `data.group` and replaces a note of the same `data.tag`. `docs/RUNBOOK.md` section 14 says
  how to set it up.
- **Colours and whites** (`act` with `set_light`). UNVERIFIED against a real Home Assistant and real
  lights:
  - that `light.turn_on` takes `color_temp_kelvin` and `rgb_color` as they are sent;
  - that a light reports `supported_color_modes`, `color_mode`, `color_temp_kelvin` and `rgb_color` as
    the in-memory house does (what each light is sent, and what `undo` puts back, are read from them);
  - that a colour-only light shows a white it is given as its nearest colour;
  - on the fast path, that a real recogniser answers "make the lounge lights red" or a sentence with a
    temperature as `HassLightSet` with a `color` name or a `temperature` in kelvin, as the scripted one
    does.

  Only the test-suite's own client has asked for a look.
- **Answers that come late or are lost**, and what `undo`, `unmute` and a yes sent again make of them.
  UNVERIFIED against a real Home Assistant and a real slow hub: the in-memory link answers late, or drops
  the connection, when a test says so. Assumed: that an action Home Assistant was sent and did not answer in
  ten seconds may still be carried out. No voice node has sent a yes again yet, or started a call over.
- **"Turn off all the lights"** for the whole house. UNVERIFIED against a real Home Assistant: that it
  answers the sentence with every light it has as a target, and with the `domain` and no `area`, as the
  scripted recogniser does.
- **Agent scenes** (`save_scene`, `run_scene`, `haso-mcp scenes`). UNVERIFIED against a real Home
  Assistant and real lights: what a scene keeps is read from `brightness`, `color_mode`,
  `color_temp_kelvin` and `rgb_color` as the in-memory house reports them, and a run sends what
  `set_light` sends. Only the test-suite's own client has saved or run one. No voice node has asked
  "save this as date night" yet, nor has a dashboard run the two commands as the service's user.
- **The vocabulary** (`house://vocabulary`: the names a key may say, most likely first, for a node's
  speech to text). UNVERIFIED against a real voice node's speech to text: whether the list helps it
  spell the house's names is unmeasured. A real Home Assistant's entity registry list does carry
  `hidden_by` (`user` or `integration`) and `entity_category`, as the scripted one does (seen on 19
  October 2026). A node may send these names, with every request, to a speech-to-text service outside
  the house. `docs/RUNBOOK.md` section 12 shows how to read the list a node is given, and why a name may
  be missing from it.
- **The `say_in_room` tool.** UNVERIFIED against a real Home Assistant and a real speaker:
  `script.turn_on` with `variables` is imitated by the in-memory house. Assumed: that it starts the
  script with the variables `room` and `message` as its fields, and answers once the script has
  started, not when it ends. Which speaker says it, and whether anybody hears it, is the business of
  the owner's script; `docs/RUNBOOK.md` section 6 has an example script and says how to try it.
- **The demo** (`haso-mcp-demo`). It runs the real server over the in-memory house, so it shows the
  rules, not how a real house answers. `serve` cannot be confirmed by a button: nobody presses one.
- **The `otlp` extra.** It is not installed where the tests run, so the one test of the exporter skips
  itself and exporting traces to a collector is untested. Logs and `/metrics` need no extra.
- **CI, other versions.** What this file vouches for is a local run of the five checks on Linux, on Python
  3.12 and 3.13, with the versions in `uv.lock`. `.github/workflows/ci.yml` runs them on Linux, on Python 3.12
  for a push to `main` and a pull request, and on 3.12 and 3.13 once a week. No result of it is recorded here.
  Python 3.14 is not among them, and `uv sync` takes it where it is installed: `uv sync --python 3.13`.
  `uv.lock` pins the exact versions CI installs and that were tested; the lower bounds of `pyproject.toml` are
  untried.
- **Review.** `tests/integration_core/golden/key_alone_reach.txt` is held still by a test, but only a
  person reading it line by line can say it is RIGHT. That reading is the acceptance test of the tier
  model. Nobody outside the project has reviewed the code for security.

## Set it up on your house (`standalone` mode)

You need Python 3.12 or newer, a Home Assistant you can reach, and a long-lived access token for a
**dedicated, non-admin** Home Assistant user. Such a user keeps this token away from Home Assistant's users,
settings and restart. It does NOT limit which devices the token can move: with either token this server is
what stands between a client and your devices, so guard the token file. Make that user in Home Assistant under
Settings -> People -> Users -> Add user, with Administrator switched off. Then sign in AS that user, in a
private window, and create the token there: the user's profile -> Security -> Long-lived access tokens. A
token belongs to whoever is signed in when it is made: one made from your own profile is yours. The server
warns once at start-up (`ha.credential.admin`) when the token is an administrator's.

Every comment below stands on a line of its own. zsh, the default shell of macOS, reads a pasted `#`
line as a command unless you run `setopt interactive_comments` first.

```sh
# 1. Install, from a checkout of this repository. With uv instead: uv sync
#    To install the exact tested versions with pip, see docs/RUNBOOK.md section 1.
python3 -m venv .venv && .venv/bin/pip install .

# 2. The token goes in a FILE only you can read. It is never a setting or an environment variable.
#    The folders secrets, data and house.local are already in .gitignore.
mkdir -p secrets data
install -m 600 /dev/null secrets/ha_token && ${EDITOR:-vi} secrets/ha_token

# 3. Say where Home Assistant is. Settings are variables that begin with HASO_MCP_:
#    docs/CONTRACTS.md section 10. Home Assistant over TLS: docs/RUNBOOK.md section 8.
export HASO_MCP_MODE=standalone
export HASO_MCP_HA_URL=wss://homeassistant.local/api/websocket
#    No TLS on your Home Assistant yet: ws://homeassistant.local:8123/api/websocket works only with
#    HASO_MCP_HA_ALLOW_CLEARTEXT=true, and the token then crosses your network unencrypted. On the SAME
#    machine, ws://localhost:8123/api/websocket needs neither.
export HASO_MCP_HA_TOKEN_FILE=$PWD/secrets/ha_token

# 4. Read your house, and write three drafts: policy.yaml, clients.yaml and household.yaml. They reach
#    the lights of ONE room, the one with the most lights. For another add, say, --room kitchen
.venv/bin/haso-mcp init --out house.local

# 5. Give the drafted node a key. keygen prints it ONCE, with the sha256 line that goes under `keys:`
#    in clients.yaml, in place of the []. Indent that line further than `keys:`, as the note there
#    shows. Every client has its OWN key: run keygen once per client.
.venv/bin/haso-mcp keygen
${EDITOR:-vi} house.local/clients.yaml

# 6. Point the server at the drafts.
export HASO_MCP_POLICY_FILE=$PWD/house.local/policy.yaml
export HASO_MCP_CLIENTS_FILE=$PWD/house.local/clients.yaml
export HASO_MCP_DATA_DIR=$PWD/data

# 7. Check, then serve on 127.0.0.1:8765. lint lists what does not resolve in your house, reach every
#    entity and routine the key can move alone, and serve stays in the foreground.
.venv/bin/haso-mcp lint
.venv/bin/haso-mcp reach
.venv/bin/haso-mcp serve
```

In a second terminal, `curl -s http://127.0.0.1:8765/healthz` answers `{"status":"ok"}`. That is
liveness only, and it says so with Home Assistant down. Whether the house is reachable is
`haso_ha_link_up` on `/metrics`.

Then make the first call, as a voice node does after a wake word. The key goes in a file, as a header line:

```sh
# Its one line is: Authorization: Bearer, a space, and the key that keygen printed.
install -m 600 /dev/null secrets/node.header && ${EDITOR:-vi} secrets/node.header
# "dry_run": true answers what would happen, and moves nothing.
curl -s http://127.0.0.1:8765/voice/mcp -H @secrets/node.header \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: tools/call' -H 'Mcp-Name: act' \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "act",
       "arguments": {"action": "turn_off", "targets": {"domain": "light"},
                     "idempotency_key": "try-1", "dry_run": true},
       "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                 "io.modelcontextprotocol/clientCapabilities": {},
                 "io.github.voice-node/turn": {"session_id": "try", "wake_word": true,
                                               "tainted": false, "sources": [], "transcript": ""}}}}'
```

It answers `"status":"ok"`, with the lights of the room under `would_change`. The last part of `_meta`, the
turn claim, is what an ordinary MCP client does not send. Without it every action, and every call of the
household mount, is `refused / tainted_session`: such a client can look things up and move nothing
(`docs/CONTRACTS.md` section 2).

What `init` gives you, and what it leaves to you:

- **It only reads the house**, and writes to a directory that is not there yet. It never writes over
  anything. Before the directory gets its name, the server itself has loaded the drafts, linted them and
  listed their reach: exactly the lights of that room, or nothing is written.
- **A "light" that may open a door is kept out.** Home Assistant shows some door releases and relays as
  lights. One that is not known to dim, and whose name or device speaks of a door, a lock or an appliance,
  is refused to every client under `never` in `policy.yaml`, until you have seen that it is a lamp. The
  names it knows are English. So read the list of lights in `clients.yaml` yourself, and look there for a
  bridge's own room or zone light too: that is one light to this server, and moves lamps in other rooms.
- **"Turn off the lights" may need one more step.** It asks for every light of the room at once, so it is
  refused while a light that is kept out stands there: give that one an area of its own in Home Assistant.
  A room of more than 6 lights is asked about first, and one of more than 12 is refused, until you switch on
  the `limits` line that `init` then writes into `policy.yaml`. The report says so when it applies.
- **Everything else is switched off.** Your scripts, scenes, calendars and to-do lists stand in the drafts
  as comments, each with why it looks safe or does not. No script is ever called safe: it can do anything.
  A calendar or a list is personal whoever writes in it: anyone who can speak to the node can have it read
  out, once you give the node that scope.
- **A name proves nothing.** What stands in quotation marks behind an id was typed into Home Assistant by
  somebody. It can keep a light out, and never lets anything in, not even the name of the room.

Then make it yours:

1. Read the three files. Delete the `#` in front of what you want, and raise `serial`.
2. After every edit run `lint` until its last line says `no problems found` (exit code 0), and read its warnings.
   One stands in fresh drafts too, and may stay: `soft_confirm.when_media_playing` is on, and has no effect with
   the voice node, which does not send `media_playing` yet. `soft_confirm: {when_media_playing: false}` in
   `policy.yaml` ends it. A cover without a device class may stay so on purpose: it is refused to every client.
   Then run `reach`, and read every line of it. `clients.yaml` is picked up within seconds, `policy.yaml` and
   `household.yaml` at the next start.
3. A voice client connects to `http://127.0.0.1:8765/voice/mcp` with its own key.
4. More rooms, a confirm button, clamps, routines with a question of their own: `examples/` shows every key
   on a fictional house, `docs/CONTRACTS.md` sections 7, 8 and 12 explain them. The key hashes in the
   examples are placeholders that authenticate nobody.
5. To look things up, give an MCP client a key of its own (`laptop` in `examples/clients.yaml`) and point it
   at `http://127.0.0.1:8765/operator/mcp` with the header `Authorization: Bearer <the laptop key>`.
   `registry_list` and `entity_get` show the area ids and the `platform` and `unique_id` of your entities,
   which is how `clients.yaml` and `policy.yaml` name things. An id shown as `[redacted]` was masked because
   it looks like a secret: read it in Home Assistant's own `config/.storage/core.entity_registry`.
   `system_log` is always listed and needs an administrator's token: with the recommended non-admin user it
   answers `history_unavailable`.
6. Before you switch on anything in `household.yaml`, read `docs/RUNBOOK.md` section 6. Then set
   `HASO_MCP_HOUSEHOLD_FILE` to its path.

To run it as its own Unix user with the token as a systemd credential, use
`deploy/systemd/haso-mcp.service` and follow `docs/RUNBOOK.md` section 1. `deploy/addon/config.yaml` is
the manifest for running as a Home Assistant app (`supervisor` mode); read the note at its top first.
The unit has run on one machine, once; the manifest has never been installed (see Status).

## Commands

| Command | What it does |
|---|---|
| `haso-mcp serve` | Runs the server: one process, one worker, loopback only. SIGHUP re-reads `clients.yaml`. |
| `haso-mcp init --out DIR [--room AREA] [--json]` | Reads the house and writes drafts of `policy.yaml`, `clients.yaml` (without a key) and `household.yaml` (all comments) to a NEW directory. The reach is the lights of one room, proven before the directory gets its name. Scripts, scenes, calendars and to-do lists are comments, each with why it is or is not safe. It needs only the settings that say where Home Assistant is, changes nothing in the house and leaves no audit record. Exit 2, and no directory: DIR exists, no such room, the house cannot be read, or a draft that does not hold. `docs/CONTRACTS.md` section 14. |
| `haso-mcp keygen` | Prints a new key once, with the hash to store. Nothing is written anywhere. |
| `haso-mcp lint` | Reports references that do not resolve. Warns of covers that lack a device class, of a client whose `key_alone` says `areas: all` with no `domains`, of a client whose anchor the fast path ignores (another room, no area, no device), of a client whose `confirm` or `routines` says something it cannot do, of members that a label, a `never` entry or a `shared` pin of their group does not cover, of things without a room that `areas: all` leaves out, of a label or a `never` entry that fits nothing or sits on an area, of things that Home Assistant describes so badly that they are left out of the house, of a `witness_max_entities` above what a yes can open, of a notes directory its group or others can write, and of `when_media_playing` while it is on, because the voice node does not say that media is playing. Its last line always sums up: `no problems found: 4 clients, 20 references checked, 1 cover without a device class`. Exit 1 when a reference or a label of `witness_scope` matches nothing in the house, when a clamp is pinned to a group, which it cannot bound, or when an audited scene sets more than its entry covers (a warning never changes the exit code); 2 when the files or Home Assistant cannot be read. |
| `haso-mcp reach` | Prints every entity and routine each key can MOVE with no witness, one line each, on standard output. It does not list the household scopes, saving scenes or what a key may read: check `scopes` in `clients.yaml` for those. Then, on standard error, one line per client that counts the entities and services it reaches alone, and says its own `confirm` and `routines` when it has them. |
| `haso-mcp insights [--since 7d] [--json]` | Sums up the audit log, offline and read-only: requests per client and tool (one column per way a call ended, and a row adds up); refusals by reason (`out_of_scope` included, although the client heard a plain miss); how often each sentence the house did not recognise came up (by digest: the log does not keep the words of a miss); how the witness button is used; how often a client with a `confirm` was asked and said yes, and which routines outside its list one called for; dry runs and undos; p50 and p95 of each tool's duration. `docs/RUNBOOK.md` section 7 says how to read it once a week. It takes no key: it reads the audit files directly, so only the service's user and root can run it. |
| `haso-mcp keys in-force` | Says which `clients.yaml` is in force, offline: the `serial` of the one a server loaded last, as the audit log has it, beside the `serial` of the file on disk. A file that does not load leaves the one before it in force, every key included. Run it after you took a key away, as the service's user (`docs/RUNBOOK.md` section 2). Exit 1: the file on disk has another serial; 2: it does not load, or no load is on record. |
| `haso-mcp keys list`, `haso-mcp keys give-back ID ...` | The keys that were taken out of `clients.yaml`, offline: whose and when. No later file revives one; `give-back` undoes a mistake, as the service's user (`docs/RUNBOOK.md` section 2). Exit 1: no key was taken out of that client; 2: the file cannot be read or written, or root ran it. |
| `haso-mcp forget-words ID ...` | Takes what the people of those clients said out of the audit log, offline, digests included. Who did what stays. The setting `audit_text_days` does it for everybody after a number of days (`docs/RUNBOOK.md` section 7). |
| `haso-mcp scenes list [--json]`, `haso-mcp scenes delete ID` | The agent scenes, offline: every scene with its id, room, number of lights, when and by which speaker it was saved, as text or as JSON for a dashboard; and deleting one, which the server notices within 5 seconds and the audit trail records. Like `insights` it takes no key, reads `data_dir` and runs as the service's user (`docs/RUNBOOK.md` section 13). Exit 1: no scene has that id; 2: the file cannot be read or written. |
| `haso-mcp policy-explain --client ID (--utterance TEXT \| --action JSON)` | Says what policy would answer to a clean turn that began with a wake word, and why. It cannot show a refusal for taint or rate, nor the "yes" asked when there was no wake word: for those read the audit trail. Evaluates only; it cannot act. Exit 1 when the answer is a refusal, also for a client that is suspended or lacks the scope. |
| `haso-mcp --config FILE COMMAND` | Names the optional YAML settings file; `HASO_MCP_*` variables override it. |
| `haso-mcp-demo tour`, `haso-mcp-demo serve [--port N]` | The demo: Elm Cottage, in memory, behind the real server. `tour` walks through the rules; `serve` serves it on 127.0.0.1 and prints the keys. Needs no Home Assistant and no files. |

`lint`, `reach` and `policy-explain` only evaluate: they write nothing into the audit log of `data_dir`.
A token Home Assistant refuses ends them, and `init`, at once, with a line that names `ha_token_file`. A Home
Assistant they cannot reach ends them after 30 seconds, with the link's last cause and `ha_url`. A
`policy_file`, `clients_file` or `household_file` path that does not exist is said to not exist.

## Documents

| | |
|---|---|
| [`docs/SECURITY-MODEL.md`](docs/SECURITY-MODEL.md) | Whom the server defends against, how, and what it does not protect |
| [`docs/walkthrough.html`](docs/walkthrough.html) | The repository in one page, with diagrams (below) |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | How it is put together and why; the request path; the threat model; the roadmap |
| [`docs/CONTRACTS.md`](docs/CONTRACTS.md) | Everything a client, an operator or an automation can depend on: tools, envelopes, confirmation rounds, `clients.yaml`, `policy.yaml`, the audit record, settings, what `init` drafts |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Installing as a service; a node was stolen; the audit log cannot be written; key rotation; covers; the household mount; listing and deleting agent scenes |
| [`docs/TELEMETRY.md`](docs/TELEMETRY.md) | Every log event, span and metric, and which deserve an alert |
| [`AGENTS.md`](AGENTS.md) | Read first by whoever changes the code, person or coding agent: the commands, the map, what to touch for each change, the gates CI enforces |
| [`docs/MAINTAINING.md`](docs/MAINTAINING.md) | For whoever changes the code: the flow with file names, how to add things, where to look, the tests |
| [`docs/ENGINEERING.md`](docs/ENGINEERING.md) | The coding standard CI enforces |
| [`examples/`](examples/) | A commented `clients.yaml`, `policy.yaml` and `household.yaml` for Elm Cottage |
| [`examples/home-assistant/`](examples/home-assistant/) | Ready to paste into Home Assistant: an automation that says "The washing is done" by writing it into a text helper the voice nodes list (`automation_washing_done.yaml`); the labels that change what voice can do (`labels.md`); pointing an MCP client at the operator mount (`operator-client.md`) |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed; contract changes are marked |

### The walkthrough

[`docs/walkthrough.html`](docs/walkthrough.html) shows the repository with diagrams: what a request
passes before anything in the house moves, the tier decision, the layers, and where to open the code for
a change. It is ONE complete HTML file that loads nothing from the network, so it works anywhere:

- **From a clone:** open `docs/walkthrough.html` in any browser (`open docs/walkthrough.html` on macOS,
  `xdg-open docs/walkthrough.html` on Linux).
- **Online:** the repository's GitHub Pages site, linked as Website in the About box on the repository's
  front page. The walkthrough is its front page; `docs/index.html` and `docs/.nojekyll` are there for
  exactly that.

A test keeps it true: every path, command, key and log event the page names is checked against the code.

## Development

```sh
uv sync --all-groups
make check
```

`make check` is exactly what CI runs: ruff check, ruff format --check, pyright, lint-imports,
pytest --cov. Tests are hermetic and socket-free: an in-memory house, a virtual clock, a strict
telemetry recorder. `docs/MAINTAINING.md` section 4 has the details. `uv run pytest tests/e2e -q`
drives the real server, keys and policy included, against the in-memory Elm Cottage, from a client's
side.

**Contributing.** Open an issue before a large change. A change needs its test, a green `make check`,
and a line in `CHANGELOG.md` when an operator or a client would notice it (marked **contract** when a
contract changes). [`AGENTS.md`](AGENTS.md) says what to touch. Before you paste output of your own
house into an issue, a test or a fixture, replace its entity ids, names and list items by made-up ones.

Problems and questions go to the repository's [Issues](https://github.com/muscaglar/haso-mcp/issues).

## Licence

MIT. See `LICENSE`.
