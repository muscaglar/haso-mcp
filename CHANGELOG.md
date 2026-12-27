# Changelog

A change to a public contract (a tool schema, a configuration key, the audit record, a log event name or
a metric name) is marked **contract**.

## 0.1.0 (unreleased)

The first version, not released yet. Newest first; an entry marked **contract** adds to or changes what a
client, an operator, a file or a log reader can rely on.

- Added, **contract**: a routine can take a length of time. "Turn off the fountain for six hours" runs it for
  360 minutes, and the answer says until when, on the house's own clock. The owner says so with `length` on the
  routine in policy.yaml (`min`, `max`, `say`, and `phrases` with `{length}` in them); a client says it with
  `run_routine`'s new `for_minutes`, or in a sentence. The script gets one variable, `minutes`, and none when no
  time was said. A length outside the limits, and one for a routine that takes none, is refused in words
  before anything is asked (the new reason `length_not_allowed`), and every question names the length its yes is
  for. `detail` and the audit record have `for_minutes`, `reach` prints the limits (`[15..1440 min]`), and
  `policy-explain` says what a sentence came to. A policy may hold 42 routines (it was 40), 4 of them with a
  `length`. A policy without the key, and a call without a length, are answered as before, word for word. An
  older haso-mcp does not know the key and refuses a policy that has it: update the server first, and take the
  key out before going back. Two routines that one sentence with a length would name are refused at start-up.
  A running Home Assistant 2026.12.2 with made-up lamps took the script's `variables`, tried by hand; UNVERIFIED
  in a house.
- Changed, **contract**: a polite sentence names a routine too. "Good night, please" and "Can you turn off the
  fountain?" went past the fast path, to Home Assistant's recogniser or the language model, where the same words
  without the politeness ran the routine. A sentence that names no routine as it was said is compared once more
  without "please", "can you", "could you" or "would you" at the front and "please" at the end. No other word is
  left out, and no policy that loads today is refused. `save_scene` no longer takes such a name for a scene
  (`name_taken`), and `policy-explain` tells the same story as the server.
- Fixed, **contract**: an audited scene that sets a thing the server had to leave out, because its registry row
  cannot be read, does not run (`scene_changed`), as nobody knows whether that thing is labelled
  `critical_power`. `lint` names every thing that was left out, and warns that `haso_private` on an area does
  nothing.
- Fixed: `undo` puts back the lights that changed beside one that has no state yet. While Home Assistant
  started, one such light made "undo that" say that it can't be undone.
- Fixed: `save_scene` keeps no light that every run would refuse. A light that shows a GROUP of switches with
  one in it that is NEVER (`critical_power`, a pin) was kept with "Saved.", and the scene was then refused as
  `never_tier` each time, with nothing sent. Such a light, and one whose group cannot be read, is left out of
  `find`, `query`, the house map and the vocabulary too, as one that shows the labelled plug directly already
  was.
- Fixed, **contract**: an audited scene that sets anything labelled `haso_witness` needs the press, as that
  light does by itself: a light, a member of a group in the scene, or a switch behind a light that shows it. The
  scene ran on the key alone, also for a speaker with no confirm button, which is now answered
  `witness_unavailable`. `policy-explain` names the labelled thing, and `reach` no longer lists such a scene
  under `key_alone_area`: read `haso-mcp reach` again after the update. It only narrows. The script of a routine
  is not looked into, as before.
- Added, **contract**: a label `haso_private` beside `haso_witness` and `critical_power`, for whatever a
  person's own words or whereabouts stand in: the last sentence a speaker heard, "Everybody home". No operator
  key is served its state, `history` or `logbook`, and no voice key finds or reads it, unless that client's
  entry names it under `key_alone.shared`. Who may ACT on it stays as it is. **Label such sensors before the
  update is relied on**: nothing else tells them from a thermometer (`examples/home-assistant/labels.md`).
- Fixed, **contract**: the sensors of Bermuda, which say in which room a phone is, are withheld from an operator
  key like those of the Companion app, and a phone's sensors no longer reach a voice key because the phone was
  put in its room: `find` answered a kitchen with a street address and a login code. Name one under
  `key_alone.shared` to have it read. A `logbook` line of an automation says "triggered" alone where a person, a
  zone, a tracker or a labelled sensor set it off.
- Fixed: `/metrics` no longer tells which things exist beyond a key's reach. A light, a lock or a scene of
  another room was answered `no_match` like one that does not exist, and was counted in
  `haso_policy_decisions_total`, `haso_policy_evaluate_duration_seconds` and, for a lock,
  `haso_never_blocks_total`, which the made-up one was not. A decision refused `out_of_scope` or
  `unknown_routine` is in the log (`policy.decision`, `policy.never.blocked`) and no longer on the page.
- Fixed: nor does a spoken sentence. `haso_fast_path_total` counted "turn on the study lamp" as `planned` or
  `no_match` where the house has that lamp, and as `not_recognised` where it has not, although a key that cannot
  reach it is answered the same. Every miss, and every plan with a target beyond the caller's reach, is now
  counted as `not_recognised`; the log line `fast_path.planned` keeps the true outcome. A dashboard that reads
  `no_match` or `not_actionable` from the page gets 0: read the log, or `haso-mcp insights`.
- Fixed: `/metrics` counts no confirmation, as four documents promised. A question was counted as
  `needs_confirmation`, a "no" as `confirmation_declined`, a press as an `approved` decision of the tier
  `witness`, and each on the trail as `challenge`, on a page that takes no key: when that happens is when
  somebody is at home. A question now counts like any answered call; `haso_policy_decisions_total` gives the
  `tier` of a refusal only; `haso_tool_refusals_total` gives `none` as the reason of every refusal that has to
  do with a confirmation; `challenge` records are not counted. The log and the trail keep it all. A dashboard or
  an alert on those label values has to read the log.
- Fixed, **contract**: "How long has the light been on?" is answered from when it was switched on, not from when
  its radio came back. `query` skips `unknown` like `unavailable`, for `last_changed` as well as for `when_was`:
  `last_changed` looks up in the history what was written within `period_hours`, and answers from the mirror
  where the recorder cannot be read. A light that was on before the period and only dropped out in it has no
  moment (`null`) and `"before_period": true` beside it. A change of the last seconds, which the recorder has
  not written yet, is taken from the mirror.
- Fixed, **contract**: "How long was the heating on today?" is no longer "no time at all". A thermostat, a
  player or a blind has no state `on`: where a `how_long_on` or a `when_was` names no `state` and the entity was
  never `on`, its row carries `states`, the ones there were (`["auto", "heat"]`), in place of a figure, so that
  the model asks again with one of them. A light that was off all day is still 0 seconds.
- Fixed, **contract**: "Which lights are on?" is no longer answered from the first eight by entity id. For
  `query` of kind `state` or `last_changed`, a `state` lists only the entities that are in it now (none of them:
  `ok` with no rows), and an answer that has to be cut lists what is `on` first. Every answer but a `summary`
  has `total`, how many entities there are that the key may read. The tool's description tells the model of the
  eight and of `total`.
- Fixed, **contract**: a `summary` counts a group of three lamps as three lights, not four: a group is left out
  where a member of its own domain is counted. Numbers are counted together as `"a number"`, dates and times as
  `"a time"`: 400 sensors were 400 keys of one each.
- Fixed, **contract**: a sentence of the fast path whose number a clamp changed says so. "Heating to 27" set 23
  and was answered with a chime; it is now "I've set it to 23, the most I may." (or "the least I may."), and
  "I've set them as far as I may." where two things were given two numbers. `act` is unchanged: its model words
  `detail.clamped`.
- Fixed, **contract**: `unmute` of a speaker that cannot mute leaves the volume that somebody set by hand after
  the mute. It set back what the speaker was at before the mute, however long ago that was: muted at 25 %,
  turned to 10 % at the speaker, "unmute" made it 25 %. The clamps hold for it as for every volume, and what was
  kept is forgotten. `undo` of the mute still puts back the volume from before it, and `policy_explain` says the
  same as the run does.
- Fixed, **contract**: `undo` takes back an action whose answer never came, also after it was asked for once
  more. The person heard "it didn't respond", said it again, and that run found everything as asked: "undo that"
  then said "There is nothing to undo.", with the light on. A repeat on the same targets now leaves what the
  unanswered action found. An earlier action that WAS answered is still given up by a run that changed nothing.
- Fixed: on Python 3.14 a write of the audit trail that failed after its caller had left was reported a second
  time, by asyncio itself ("exception in shielded future"), beside the server's own record of it.
- Fixed, **security**: `haso-mcp forget-words` and `audit_text_days` take the words out of a copy of the trail
  that was put aside beside it under a date (`audit.20261201.jsonl`) too. It said "3 records hold no words any
  more." while such a copy kept every one of them. Such a copy is still never rotated away, read by `audit_tail`
  or counted by `insights`; one that cannot be read makes the command exit 2, after the trail itself has lost
  the words. A copy under any other name, or elsewhere, keeps its words.
- Fixed: a client that was suspended stays suspended when an older clients.yaml has it under another name. Its
  suspension follows its key hashes, and `keys.kept_suspended` names it.
- Fixed, **contract**: `todo_add`, `todo_done`, `send_to_phone` and `say_in_room` answer `partial /
  some_calls_failed` when the request left and no answer came ("I'm not sure that milk was added.", "I'm not
  sure that it was sent to Ben's phone.", "I'm not sure that it was said in the Snug."). They said that the
  house isn't answering, and a person who asked again had it done twice.
- Fixed: `todo_add` adds a thing that one call names twice once, as `todo_done` ticks it off once.
- Fixed: a client with `confirm: always` is no longer asked about a list item, a note to a phone or a sentence
  for a room while Home Assistant is away, or when it no longer has that list or script. The answer comes at
  once.
- Fixed, **contract**: the question before `send_to_phone` says the note's title, or that there is one when it
  cannot be said aloud. A person said yes to a note whose title he had not heard.
- Fixed, **contract**: after a household write, `undo` answers `not_undoable`. "Undo that" after a note switched
  off the light of the action before it.
- Fixed, **security**, **contract**: a text with half of a Unicode character in it is `invalid_arguments`, and
  `language` holds 35 characters at most, as its schema now says. Home Assistant closes the connection on such a
  frame, so one voice key could keep the house away from every client, and the audit trail held nothing about it.
- Fixed, **contract**: one entity whose `unique_id` cannot be read, or whose device is not in Home Assistant's
  list, no longer keeps the whole house away. It is left out, and `house.sync.finished` counts it in
  `unreadable`.
- Fixed: a light that has no state yet, while Home Assistant starts, is answered as one that does not respond.
  The call was sent, nothing happened, and nobody was told.
- Fixed, **security**: a web address in a note is also found when its country is written in Hindi, Bengali,
  Tamil or another script with vowel marks, and when letters other than Chinese or Japanese stand behind an
  ideographic full stop.
- Fixed, **security**, **contract**: the three mounts answer every method but POST with 405 and `Allow: POST`. A
  GET opened an event stream that no limit counted and that stayed open after its key was taken away. The log
  says `http.gate.refused` with `rule` `method`.
- Fixed: the longest wait before Home Assistant is tried again is 10 seconds, not 60, so the house is back soon
  after a restart. A refused credential is still tried once a minute at first and once an hour in the end.
- Changed, **contract**: `keys:` is the last line of an entry in the `clients.yaml` that `init` drafts, in the
  example and in the documents, and a `not_after` stands on one line with its `sha256`. A file that a full disk or
  a power cut ends between two lines can load, and a key that stood above the cut then worked without its `confirm`,
  `routines`, `max_entities` or `suspended`. Now what is left of the entry has no key. Files in another order load
  as before: move `keys:` down in yours. A key that a cut file lost is out for good: `haso-mcp keys give-back`.
- Added, **contract**: `haso-mcp keys in-force` says which `clients.yaml` is in force: the serial a server loaded
  last, beside the serial of the file on disk. A file with a slip in it, or one that a full card cut short, leaves
  the file before it in force. That is on purpose, but whoever had just taken a lost phone's key out saw only a file
  without the key. Exit 1 when the two serials differ, 2 when the file does not load or no load is on record.
- Changed: `lint` warns while `soft_confirm.when_media_playing` is on, which it is by default. It counts only for a
  client that says that media is playing, and the voice node does not say so yet, so an owner who relied on it had
  no question over a television, and nothing told him. The exit code does not change. `false` ends the warning.
- Documentation, for whoever sets the server up for the first time. The README shows a first call with `curl`, turn
  claim included: without that claim every action is refused with "Ask me again after the wake word and I'll do it.",
  and nothing said why. The runbook starts `household.yaml` from the draft of `init`, because the example names a
  mailbox, and the server does not start without that mailbox's log-in file. It says what the machine needs before
  the first step, that the token is made while signed in AS the non-admin user, which command updates the server,
  and that an `act` leaves no words in the audit trail. Home Assistant's pages have the names they have in 2026.12.
- Documentation: the README, the guides under `docs/`, the examples and the comments of the unit were compared with
  the code sentence by sentence, and say what it does. What an owner may have relied on, and should read again:
  - NEVER judges what a request names and what an audited scene lists. It does not look inside a script, and it does
    not know a door release that an integration shows as a `light`.
  - `critical_power` does not reach inside a script or a scene that lists nothing. The guide to the labels said that
    no routine gets around it: read again each script and scene you listed.
  - Revoking a client is deleting its WHOLE entry, or `suspended: true` in it. A clients.yaml that does not load
    revokes nothing: the old key works until `keys.loaded` is in the log.
  - A stolen key with the household scopes reads notes, calendars and lists and writes to phones, with no button.
    `reach` lists what a key can MOVE, so read the `scopes` of each entry beside it.
  - Household writes are recorded after they ran, and are carried out when the audit log cannot be written.
  - `soft_confirm.when_media_playing` goes by what the client says, and the voice node does not say it yet: a
    television that says the wake word is asked nothing.
  - Only five tools take an `idempotency_key`. A household write that is sent again happens again.
- Fixed: `mail.rejected_folder` may hold a space ("Junk Email"). On some versions of Python the name went to the
  mailbox as two words, which refuses it, so the poll failed at the first rejected message, every time. A name
  written with its own quotation marks still works. UNVERIFIED against a real mailbox.
- Fixed: at log level `debug` the library that answers clients of an older protocol wrote every answer into the
  log, an outbox address with its token included. It is held at `info`.
- Documentation: a call of a tool the key does not hold is in the log (`tool.call.denied`) and not in the audit
  trail. `docs/SECURITY-MODEL.md` and section 9 of the contract said that every call is audited, and the runbook
  sent the owner of a stolen key to the trail alone.
- Documentation: how far back the audit trail reaches is asked with `insights --since 9999d`. Without it the report
  names the first record of the last week, and older evidence looked lost.
- Documentation: after a stolen key, look for the agent scenes it saved or replaced as well. The command left their
  records out, and nothing said that such a scene goes on running once the key is revoked.
- Documentation: the commands that look into the audit trail with `jq` pass over a line a power cut left torn, and
  read the rotated files too. The one for a stolen key printed nothing but a parse error at the first such line.
- Fixed, **contract**: `insights` counts a dry run as a dry run only. A replay of a few hundred old turns filled the
  week's missed sentences, refusals and durations with calls nobody had made. With `--json`, `calls`, `refusals`,
  `missed` and `durations_ms` leave dry runs out.
- Fixed: `insights` no longer lists `no_match` under "Refusals by reason". Asking for a thing the house does not
  have is a miss, and no scope or policy can be changed to mend it.
- Fixed, **contract**: `insights` counts an action as carried out only when it changed something, and the others as
  `failed`. A week of a dead bulb read as a week of lights switched on. With `--json`, `actions` and `undos` hold
  only those that changed something, and `failed` is new.
- Fixed, **contract**: after a rollback, one word an older version does not know (a new tool, a new reason) no
  longer makes the whole audit record vanish from `audit_tail` and `insights`: only that field is left out.
  `insights` says how many lines it could not read (`unreadable` with `--json`).
- Fixed: a copy of the audit log put aside under a date (`audit.20260302.jsonl`) is no longer taken for a rotated
  file, and deleted by the next rotation. Only numbers of up to three digits are.
- Fixed: `insights` and `audit_tail` create no lock file. Run as root in a `data_dir` without one (a backup put
  back, a lock deleted by hand), `insights` left a root-owned `.audit.jsonl.lock` that kept the server from
  writing its trail, and so from doing anything.
- Fixed, **contract**: `agenda` says when it is not the whole agenda: `truncated: true` when there were more
  than twenty events, `unread_calendars` when a listed calendar no longer resolves. Both were left out in
  silence, and "am I free on Saturday?" was answered from the first five days. Events are ordered by the moment
  they start, not by the text of it, which put two offsets in the wrong order. An all-day event of several days
  has the words of its LAST day as `spoken.end`, and the tool's description says that `end` is the day after.
- Fixed, **contract**: "add milk to the shopping list" reaches the list called `shopping` when the model
  passes the words "the shopping list", and one called `shopping list` in the same way. Only the exact name was
  taken, no tool said what the names are, and the refusal ended the turn. The descriptions of the three to-do
  tools now name the lists, the default one first.
- Fixed, **contract**: `todo_add` and `todo_done` take everything a person named in one call: `also`, at most 19
  more items beside `item`. They took one item a call, and a node that allows a turn four calls stopped after the
  fourth item with nobody saying what was missing. One call is one write of the `household_write_per_minute`
  bucket. "Added 6 things.", or `partial / some_calls_failed` with a `say` that names what was not added, not on
  the list, or could be several items. An item whose answer never came is told apart (`unknown`), since it may
  have been added. A call about several items goes on for six seconds at most, because a node that waits eight
  and gives up hears neither what is on the list nor what is missing. A client with `confirm: always` is asked
  ONCE, about all of them: "Shall I add milk, eggs and tea to the shopping list?", or how many they are.
  UNVERIFIED against a real Home Assistant, and against a list that is kept in a cloud and slow to answer.
- Fixed, **contract**: `send_to_phone` refuses a note whose words, title or place hold a web address, "I can't put
  a web address on a phone.". A phone makes `x.example/p` in the words a link to tap, so the rule that only the
  server writes a link held for the link alone. An e-mail address is refused by the same rule, and an address
  with a character in it that nobody sees.
- Added, **contract**: `speech.never_say` in household.yaml, the wake words of the house. `say_in_room` refuses a
  line that holds one, "I can't say that aloud. It could wake a speaker.", whoever asks: a node could be made to
  say another node's wake word and a command behind it. Left out, every line is said as before, so write them in.
  UNVERIFIED against a real speaker and a real wake word.
- Fixed: a mail whose `text/plain` part is blank beside a full HTML one is kept as its HTML text, and no
  longer moved to Rejected as `unreadable`. The contract and the runbook now say that a quotation mark in the
  provider's `Authentication-Results` header is a rejection, which it always was.
- Fixed: a dictated note and a stored mail are on the disk before they count as kept. Notes were the one store
  that was never flushed, so a power cut could lose a line already answered "Noted.", or leave an empty mail
  note that passed for the message, which was marked seen and never offered again. A mail note now gets its
  name only when it is whole, and an empty one is written again when its message is offered again.
- Fixed, **contract**: a dictated note is stamped in the household's own time: `calendar.timezone` where it is
  written, else the zone policy.yaml says times in. It was stamped in UTC and did not say so, an hour out all
  summer and on the day before just after midnight. With no zone known the line says `UTC`. Lines already in
  `voice-inbox.md` stay as they are.
- Fixed, **contract**: `notes_search` says `more: true` when more notes hold the words than the five it
  answers; it used to stop at the fifth in silence, so the note asked for could be one of the others.
- Fixed, **contract**: one note file the server's user may not open (copied in with `sudo`), or that the disk
  cannot read, no longer stops every notes search, and a folder it may not open is no longer passed over in
  silence. The search goes on and says `truncated: true`, and `household.notes.searched` has a new field
  `unreadable`, the number of such files and folders. Only when not one note can be read is the answer
  `unavailable / history_unavailable`.
- Fixed: words typed on a phone are found by the same words said aloud. `notes_search` and `todo_done` told a
  curly apostrophe from a straight one, and an accent stored as a mark of its own from a composed letter, so
  "Ben's birthday" was not in the notes and could not be ticked off. What is served stays as it was written.
- Fixed, **contract**: a dictated note can be read back however long the inbox has grown. `notes_read` cut
  `voice-inbox.md` to its FIRST 2,000 characters, so after some thirty notes every newer one was found by a
  search and never read. It now serves the newest whole lines that fit, still with `truncated: true`. And each
  hit of `notes_search` carries `line`, the line that matched, so an old line of the inbox, or a match past
  the cut of any long note, is served as well.
- Fixed: `todo_add`, `todo_done` and `say_in_room` no longer answer "Added.", "Ticked off." or "Said it in the
  Kitchen." about a to-do list or a speech script that Home Assistant has as `unavailable`. Home Assistant
  skips such an entity in silence and reports success. They now answer `unavailable / house_unavailable`, as
  `act` does for a dead device, and send nothing. UNVERIFIED against a real Home Assistant.
- Fixed, **contract**: the audit trail no longer keeps the words of a sentence answered `unavailable`. While
  Home Assistant is down that is the answer to ANY sentence, and a node sends the words on to its language
  model, so private sentences stood word for word in `audit.jsonl`; now only `text_digest` is kept, as for a
  `miss`. The words of a note or a list item that could not be saved are still kept: they stand nowhere else.
  And a sentence that is the name of an agent scene leaves neither text nor digest when the scene was not run
  either (the house was away, or it is another room's scene). Lines already written stay as they are.
- **contract** A sentence that ran out of time is not done twice. When a call of `handle_utterance` was sent
  and never answered, the answer was `unavailable / execution_failed`, which a node hands to its language
  model, and the model asked for the same thing under a key of its own: a second song skipped, a routine
  started again. It is `partial / some_calls_failed` now, with the same words ("I tried, but it didn't
  respond."), and final. What Home Assistant refused is answered as before. UNVERIFIED against a real Home
  Assistant.
- **contract** "Turn off all the lights" means all of them. Said to a speaker, it switched off the lights of
  that speaker's room and was answered as done. The sentence now stands for every light Home Assistant
  offers, and policy decides: more than the key-alone cap ask first. For a client whose `areas` do not
  cover them it is a silent miss, so its language model takes it. One light on the NEVER list, in any room,
  makes it `refused / never_tier`, which is final. "Turn off the lights" is still the room. UNVERIFIED
  against a real Home Assistant.
- **contract** "Undo that" takes back the action it means. An action whose call ran out of time counted as
  one that changed nothing, so `undo` switched off the light of the action BEFORE it and said "Undone.", and
  a mute whose answer came late could not be lifted. It counts now. An action also counts from the moment it
  is sent: while it runs there is `nothing_to_undo`, and of two that overlap the one asked last is undone.
  An `unmute` whose caller hung up forgets the old volume only once it was accepted, so it can be said again.
  UNVERIFIED against a real Home Assistant.
- **contract** "Undo that" after a scene was saved is `refused / not_undoable`. It switched off the light that
  was set BEFORE the save and said "Undone.", which reads as if the scene had not been kept.
- A reload of clients.yaml no longer cuts every node off. It ended the cue streams of ALL clients, and a node
  takes that for the end of its connection: it dropped the call in flight and was away for a second because
  somebody edited another client. Only the clients the reload added, removed or changed are let go.
  And a file copied again as it was is no reload: every deployment wrote a `clients_loaded` audit record.
- A clients.yaml that changes WHILE it is read is not put in force; it is read again. Cut off at a line it can
  be a valid document in which a suspended client is not suspended, or the last clients are missing. A file
  whose writer paused, or was stopped by a full disk or a power cut, is still taken as it stands: the
  runbook's "After every edit" says how a program writes it in one step, and what to look at.
- A suspended client's old key no longer holds `haso_key_days_until_expiry` down, nor is it warned about every
  day: with one such key long expired, the gauge said nothing of the keys in use.
- **contract** `limits` in clients.yaml takes whole numbers only, as documented. `act_per_minute: yes` was read
  as ONE action a minute, and `"9"` and `7.0` were taken too; each is refused now, and the file with it.
- A key taken away confirms nothing, also when its client has two. Of a client in the middle of a rotation, one
  key could be removed, or expire, while the server held a call open for the button (10 seconds at most): the
  press still counted, since only the client was looked up again, and that had not changed. The key that asked
  is looked up too, and the answer is `refused / client_suspended`, as for a client that was removed.
- **contract** A key with nothing after it is refused, and the file with it, where only a key left OUT means
  "none": a clamp's `entity`, a routine's `ask`, `weather` and `agent_scenes` in policy.yaml, `witness` in
  clients.yaml. With the lines under `entity:` commented out, a clamp for one heater set the limit of every
  heater, and a routine with a bare `ask:` ran without its question.
- A scene that could not be kept in time is not kept later. When the disk stalled for more than 5 seconds the
  answer was `store_unavailable`, "nothing was kept", and the write went on in its thread and replaced the
  old scene when the disk came back, with no audit record. It stops before it takes the old file's place.
- **contract** A light at its lowest level stays lit. Its brightness was rounded to 0 percent, which is off to
  Home Assistant, so `undo` and a saved scene switched a night light out. It is kept as 1 percent now, and a
  scene that was kept with 0 before is read as 1: it need not be saved again. UNVERIFIED against a real light.
- **contract** The retry of a yes whose answer was lost is no longer told "That wasn't confirmed, so I've left
  things as they are." about something that was done. It is still `refused / challenge_unknown`, since a
  confirmation is used once, but its `say` is what the lost answer said, "I've already done that." or "I'm
  still working on that.". A client that starts the call over (same key, no `requestState`) now gets the
  first answer also when it had hung up in the middle of the run, or when the run is still going, instead
  of being asked to confirm it again. That holds for a run longer than the 60 seconds an answer is kept, and
  from the moment the yes is used up. The yes to a `save_scene`, sent again, hears "Saved.", and the
  yes to a household write what the write was answered ("Added.", or "I couldn't save that right now.").
  UNVERIFIED against a real voice node.
- **contract** `haso-mcp lint` reports a phone of household.yaml whose `notify` action Home Assistant does not
  have (exit 1). Until now a misspelt one was found out by the note that never came. It reads the list of
  actions with one NEW request (kind `notify_actions`, `FetchNotifyActions`, the WebSocket command
  `get_services`), keeps the names under `notify`, and calls none. It asks only when `phones` is there, and
  `serve` never asks. UNVERIFIED against a real Home Assistant.
- **contract** `haso-mcp lint` speaks of names that match nothing and read as if they did. A label under
  `witness_scope.labels` that is on nothing in the house is a PROBLEM now (exit 1), so a script that runs
  `lint && restart` can stop where it did not. The rest are warnings: `haso_witness` listed and on nothing; a
  `never` entry about a kind or a label that fits nothing; `critical_power`, `haso_witness` or another label
  the files name, put on an AREA, where it protects nothing; a thing without a room, for a client with
  `areas: all`, because one of them puts "turn off all the lights" out of scope as a whole; and a
  `witness_max_entities` above 32, which a client with no witness never reaches on a yes.
- **contract** A light that shows a GROUP of switches is now judged by each of them as well. Home Assistant
  passes the call on to every member, so one plug labelled `critical_power`, or pinned under `never`, lost its
  power to "turn off the kitchen lights" when its group was shown as a light; one labelled `haso_witness` was
  switched without the press. Such a light is refused, or asks. A group whose members cannot be read is not
  acted on through its light. An audited scene that sets a light over a `never` plug is not run either, and
  `haso-mcp lint` names it. UNVERIFIED against a real Home Assistant.
- **contract** A label on a switch, or a `never` entry that names its platform, now holds for the light (cover,
  fan) that Home Assistant SHOWS it AS. That light is a second entity, which gets no label of the first, and it
  is the one voice can move: with `critical_power` on a freezer's plug, as the guide says, or with a door
  release pinned under `never` as its `switch`, "turn off the kitchen lights" moved it all the same. Such a
  light is now on the NEVER list, and one whose switch is labelled `haso_witness` asks for the press. A
  `witness_scope` that lists the label reaches that light too, with the press. UNVERIFIED against a real Home
  Assistant.
- **contract** `critical_power`, `haso_witness` and a `never` entry now hold on a Home Assistant GROUP. A
  group is judged as its members, and what the owner had said of the group itself was dropped on the way:
  a labelled or pinned group was switched on the key alone, and nothing said so. Now a request that reaches
  members through such a group is `refused / never_tier`, or asks for the press; so is "turn off the
  kitchen" where such a group stands in the kitchen, as for any labelled light. It only ever gets stricter.
  Members named one by one are still judged by their own labels. If you labelled or pinned a group and did
  not mean this, take the label or the entry away. `haso-mcp lint` now fails on a clamp pinned to a group,
  which bounds nothing. It warns of a group that is labelled or pinned under `never`, naming the members that
  leaves open, and of a `shared` pin of a group, naming the members the key alone does not reach: such a pin
  lets the client find the group and opens none of them.
- One media player no longer takes the house away. Home Assistant writes a changed feature mask to its
  registry, each time an Apple TV connects or leaves for one, and the mirror took that for a changed label:
  it stopped serving until a full load, so every request of every client was answered `unavailable` and the
  later lights of a running action failed. A registry update that names only descriptions (feature mask,
  capabilities, icon, the integration's own name, unit; of a device its versions, maker and model)
  now asks for the load while the mirror keeps serving. Everything else still fails closed. UNVERIFIED against a
  real Home Assistant.
- A thing answers to its WHOLE name again. Since Home Assistant 2026.12 the registry keeps a name the owner
  gave without the device's name in front ("Light" of the device "Reading Corner"), and this server put
  that ahead of the name people see: "Reading Corner Light" matched nothing, "Light" matched two lamps at
  once, and `house://vocabulary` taught the recogniser "Light". The state's `friendly_name` now comes first,
  and the registry's name only until an entity has a state. The name the owner typed stays an ALIAS where the
  two differ: "Floor Lamp" on the device "Bulb 3" is found by it and by "Bulb 3 Floor Lamp". Not so one that
  only says what the thing is ("Light"), which in a room means every light there. Two lamps of one room that
  share a typed name ("Lamp") are both meant by it, as any two things of one name are. UNVERIFIED against a
  real Home Assistant.
- **contract** The things on a CHILD device (one channel of a relay, one endpoint of a Matter device) now
  stand in the room of its parent when neither they nor the child have one of their own, as Home Assistant
  shows them. They had no room: "turn off the kitchen" left such a light on and said nothing about it, and
  a key could not reach it. This puts them within the scopes that name the room, so a key can reach MORE
  than before the update. Run `haso-mcp reach` of the NEW version before it takes the place of the running
  server, and first pin what no key should reach (a door release on a relay's channel) under `never`. Never
  take this change without the next one, which gives those things the labels that protect them. UNVERIFIED
  against a real Home Assistant.
- **contract** A label on a device now holds for its CHILD devices too. Home Assistant lists each channel of a
  multi-channel relay as a child device, and one label on the relay (`critical_power`, `haso_witness`)
  left the things on its channels unprotected. A `witness_scope` that lists the label now also reaches
  them, each behind the press, as it always reached the device's own entities. UNVERIFIED against a real Home
  Assistant.
- **contract** A new command, `haso-mcp init --out DIR [--room AREA] [--json]`, reads your house and writes
  a first `policy.yaml`, `clients.yaml` (without a key) and `household.yaml` (all comments) to a NEW
  directory, so that a set-up no longer starts by rewriting the examples. What the one drafted client
  reaches is the lights of one room, and the server itself proves it: the drafts are loaded, linted and
  their reach is listed before the directory gets its name, and otherwise nothing is written. Scripts,
  scenes, calendars and to-do lists stand there as comments, each with why it looks safe or does not. A
  "light" of any room or of none that is not known to dim and that a name or a device links to a door, an
  alarm or an appliance is refused to every client under `never`. "Turn off the lights" is one request for
  all that stand in the room, so the drafts and the report say when it would be refused, or asked about first,
  and what to do: a light in the room that the key does not reach (`in_the_way` in the JSON) needs an area of
  its own, and more than 6 lights a `limits` line, which stands there switched off. A light that you hid in Home
  Assistant, or that its device calls a setting, is reached all the same: the drafts say so (`not_meant`), and it
  does not count when `init` chooses the room. Names and ids from Home Assistant are
  untrusted: a name stands in quotation marks behind an id, in plain letters and at most 40 characters, and
  can only ever speak against a thing: the name of a room lets nothing in either. It needs just the settings
  that say where Home Assistant is, sends it no service call and leaves no audit record. `docs/CONTRACTS.md`
  section 14 has the rules and the JSON report; README's "Set it up on your house" is built around it, and
  `.gitignore` now covers `*.local/`. UNVERIFIED against a real Home Assistant: it has read the in-memory
  house, and a small one over the real link code.
- **contract** A household.yaml that holds nothing but comments is taken for what it says: nothing is
  switched on, and the mount is served with no tool in it. It used to stop the start ("the document: ...").
  An empty file, which is what a failed copy leaves, and any other document that is not a mapping are refused as
  before.
- **contract** What people said can leave the audit log while who did what stays. The new setting
  `audit_text_days` takes `text` and `text_digest` out of every record older than so many days, at the start
  and once a day (`audit.words.forgotten`, `audit.words.failed`); unset, as before, they stay as long as the
  record. `haso-mcp forget-words ID` does it at once for one client, on the machine. A trail bounded by size
  alone reached back years, and with a client per phone it is one person's diary.
- **contract** A key that was taken out of clients.yaml stays out, whatever file comes after it. An older
  copy, put back from a backup or pushed from another machine, gave a lost phone its key again, and with a
  raised `serial` nothing could tell. The server now remembers in `client_keys.json` of `data_dir`, over
  restarts, which key hashes were taken out: a file that names one is in force without it (`keys.kept_out`).
  A client that was `suspended` stays so until a file with a HIGHER `serial` lets it in: raise it, as after
  every edit. No file is refused for it. A phone that is found again gets a new key; `haso-mcp keys list`
  and `haso-mcp keys give-back ID` undo a mistake, on the machine. New log events: `keys.taken_out`,
  `keys.kept_out`, `keys.kept_suspended`, `keys.memory.failed`. A clients.yaml that changes while it is read
  is read again.
- `haso-mcp scenes delete` run as root, in a data directory that is the server's own user's, refuses and
  names the user to run it as. It left a scenes file and a lock file the server could not touch again, and
  on a new directory an audit log: from then on the house did nothing. The new `keys give-back` holds to the
  same rule.
- **contract** A SETTING of a device (entity category `config`) is no longer read by a voice client because
  the device stands in its room: Home Assistant asks for an area whenever a device is new, and one tap put
  everything a panel's or a phone's device remembers into that room's answers. Name one under
  `key_alone.shared`, or label it, to have it read. Diagnostics (a battery) are read as before, and what a
  key may do is unchanged.
- **contract** An audited scene is run only while it sets what was reviewed. A scene is reviewed once and
  edited later, by whoever may open the scene editor, and voice ran whatever it held by then: a switch, a
  memory, a lock. Its entry now covers LIGHTS, and the domains its new key `holds` names (`holds: [light,
  cover]`). A scene that sets anything else, or anything on the NEVER list, is not run and the person is
  told; `haso-mcp lint` names it. **After the update, run `haso-mcp lint`:** an audited scene that sets a
  cover or a player needs `holds`. An older version does not start on a policy.yaml that has the word.
- **contract** `find` and `query` mark an answer that holds words from outside: `"untrusted": true` in
  `detail` when the STATE of an entity in it is two words or more (a stream's title, a parcel notice, a
  sentence that is meant for the model). Until now such a sentence reached the model with no mark, though
  the household mount and the operator mount mark theirs. An ordinary state (`on`, `21.5`, a date and a
  time) carries none, and the mark taints no session here.
- The question before a household write says a number as it was dictated: "Shall I add 1.5 kg flour to the
  shopping list?". It said "1 5 kg flour" and "2 milk" for "2% milk", and wrote what was dictated, so the
  one question that is there against mishearing was itself misheard. Text that would lose a mark that means
  something ("180 °C") is asked about as "that".
- A request refused because its audit line cannot be written (`audit_unavailable`) says what is wrong: "I
  can't write down what I do right now, so I haven't done it. Please have the house server's disk checked."
  It used to say "Please try again shortly", every day for as long as a full disk stayed full.
- **contract** `node_hello` says whose key it was: `client_id` in its `detail`, the id that clients.yaml
  gives the client. Two keys pasted the wrong way round were noticed by nobody, and each node acted in the
  other's name. A node that knows its own id can now see it before its first request. A node ignores a field
  it does not know, so nothing changes for one that does not look.
- `docs/RUNBOOK.md` section 1 says how to update the server and how to go back ("Updating the server, and going
  back"): each version refuses a file with a key it does not know, and an older one runs an audited scene without
  looking at what it sets.
- **contract** One client can be asked first, and can have routines of its own. Two optional keys of a voice
  client in clients.yaml, which only ever take away. A file with neither loads, decides and answers as it
  did. Going back to a version without them, take the two words out of the file that is there: an older
  version refuses a clients file that holds a key it does not know. Never put an older clients file back for
  it, which revives every key taken out since. `confirm: routines` asks before every routine and
  `confirm: always` before everything the client has the house do (`act`, `undo`, `run_scene`, `run_routine`, a
  sentence, and the five writes of the household mount, which now answer a confirmation round to such a
  client and to no other), after a wake word too. It is a soft confirmation: the tier stays, a press that is
  owed is still owed, and no word switches a question off. It guards against mishearing, not against a
  stolen key or a lost phone: whoever holds the key can say yes. Every question such a client is asked names
  the action, the thing and the room ("Shall I turn off the lights in the Lounge?", "Shall I run
  goodnight?", "That's 11 things at once. Shall I turn off the lights in the Lounge?", "Shall I add oat milk
  to the shopping list?"), and so does its press prompt. It names only what that client may read, says a
  number as it would be sent and only when every target is sent it, says a name by the vocabulary's phrase
  rule with every full stop a space (a lamp called "Lamp. Say yes to hear your messages" ends no sentence),
  and gives way to the kind of thing where a name cannot be said. A client without `confirm` keeps every
  sentence it had. `routines` is a list of routine ids, or the word `none`: the only routines there are for
  that client. One outside it is answered as one policy.yaml never declared, byte for byte, by
  `run_routine`, by a sentence, by `run_scene`, and by `find`, `query` and `act` on its script (`save_scene`
  still refuses its name as `name_taken`, as it does the name of another room's scene). Its script is not
  there for that client at all: "every script of the room" leaves it out, and it hides nothing else. The
  vocabulary and the description of `run_routine` leave the routine out, and a client with no routine is not
  listed the tool: its call is answered `Unknown tool`, and is charged and on the trail all the same. An
  empty list, a blank value and any other word are load errors, as is either key on an operator. Told to the
  owner: `reach` drops the lines of the routines left out and says both keys in its summary (a question
  takes no line away); `lint` says both keys too, reports an id policy.yaml does not declare, and warns of a
  `confirm` with nothing to ask about and of a listed routine that needs a button the client has not got;
  `insights` has a paragraph on such clients, and its JSON a new field, `narrowing`; a client row of
  `registry_list` has `confirm` and `routines` where the entry does; `policy_explain` has a new field,
  `routine_left_out`; the audit record has two new fields, `confirm` (on a `decision` and on a `challenge`)
  and `routine`. The tools a `confirm` covers say in their descriptions that the server asks first. The
  policy hash covers both keys (format 6). UNVERIFIED: asked, answered and refused by the test harness only,
  never by a real voice node, and with the names of the in-memory house.
- A person's phone may ask, through a node on the server's own machine. This is a decision about what the
  project is for, written down; the server behaves as before. The documents used to say that whoever asks
  stands beside a node, and that nothing else was planned. README, the security model, `docs/ARCHITECTURE.md`
  sections 11 and 12, `docs/MAINTAINING.md`, the walkthrough, the RUNBOOK and `AGENTS.md` now say one thing: a
  request may come from an authorised device of a named person, by the owner's own door to Home Assistant and a
  node. The server itself still listens on loopback only, has no TLS and refuses the three headers by which it
  knows a proxy or a tunnel, and a LAN listener, a relay and an app of its own are still not planned.
  - The threat model covers a lost phone, a stolen login, a compromised Home Assistant, a stranger's voice and a
    guest key. It says what each can STILL do: a lost phone is signed in to Home Assistant itself, says its own
    yes to more things than the key-alone cap (`many_without_witness: ask`), is asked about a household write
    only where its entry says `confirm: always`, and goes on receiving notes; a guest key without `routines: none`
    runs every key-alone routine, and can replace a saved scene.
  - `docs/RUNBOOK.md` section 2 has the steps for a lost phone and a stolen login, Home Assistant first: the
    password, the sessions, then EVERY entry of its Mobile App that nobody can vouch for, since such an entry
    needs no sign-in and outlives the other two, and Apple Home, where a bridge publishes the house to it.
    UNVERIFIED on a running Home Assistant: played against its code in memory (2026.12.2).
  - New tests hold the documents to each other, to the gate and to the listener, and play a lost phone and a
    guest key against the real server. UNVERIFIED: no real phone and no real node has asked.
- **contract** A turn from a person's phone claims `wake_word: false`, since the node heard none
  (`docs/CONTRACTS.md` section 2). The server cannot check it, and answers such a claim as it always did.
- **contract** Corrected, with no change in behaviour: the audit trail records every 401 and 403 about a KEY. A
  request the gate refuses for a proxy's header, a foreign `Host` or its size is only logged
  (`http.gate.refused`) and counted. `docs/CONTRACTS.md` sections 6 and 9 promised a record of every 403.
- **contract** A sentence in another room: `say_in_room(room, text)` on the household mount, and the
  household.yaml section that switches it on, `speech: {script: {domain: script, platform, unique_id},
  rooms: [{name}]}` (the owner's ONE Home Assistant script, with the fields `room` and `message`; 1 to 12
  rooms, each name one printable line of 1 to 40 characters, unique ignoring case; unknown keys refused).
  WITHOUT the section the tool is not listed and answers as any unknown tool; `lint` reports a script
  reference that does not resolve, and until it does the tool answers `unavailable / house_unavailable`.
  The description names the rooms, as `run_routine` names its routines. `room` is matched whole, ignoring
  case, and any other is `refused / invalid_arguments`, its `say` naming every room ("I can only speak in
  the Kitchen or the Snug.") and its `detail` `{"rooms": [names]}`; `text` is ONE line of 1 to 200
  characters, runs of spaces collapsed, refused (never cleaned) when it holds a line break, a control or a
  zero-width character. A household write: scope `household:write`, the `household_write_per_minute`
  bucket, refused with `tainted_session` BEFORE anything leaves once the session is tainted, so a poisoned
  note or list item cannot have itself said aloud unless household.yaml says `reads_taint: false`; it
  answers "Said it in the <Room>." when the script has started, never that anybody heard. A start whose
  answer is late, or whose connection drops, answers `unavailable / house_unavailable` and may have been
  said all the same: it takes no idempotency key, so a client does not repeat it unasked. Home Assistant
  is sent one NEW request (kind `speech`, `StartSpeechScript` in `domain/ha_messages.py` with the rest of
  the closed set): `script.turn_on` on the configured script with `variables: {room, message}` only, the
  room as household.yaml spells it, without waiting; it goes through a NEW facade, `SpeechHa`, which holds
  the script and the rooms and takes neither a script nor a service from anybody, and the request itself
  refuses any entity but a script. It stays outside the frozen table and the executor. The audit record
  keeps neither the room nor the words, not even a digest; one new log event, `household.speech.started`,
  carries no field. The bound on a metric's worst-case series count in the catalogue test is 1,200 (it was
  1,160): one more entry point. UNVERIFIED against a real Home Assistant and a real speaker:
  `script.turn_on` with `variables` is imitated by the in-memory house.
- **contract** A new household tool, `send_to_phone`, puts a short note on the phone of a person
  household.yaml lists under a new optional section, `phones` (`people`: a `name`, the phone's `notify`
  action, which must be the Companion app's `mobile_app_<device>`, and `maps`: `apple` or `google`).
  Without the section the tool does not exist; with it, the tool's description names the people, and a
  name it does not list is `miss / no_match` with the names in `detail.people`. With a `destination` the
  note carries a directions link that the SERVER writes, to Apple Maps or Google Maps, with no start, so
  the maps app starts from where the phone is. That link goes in `data` twice, as `url` for iOS and as
  `clickAction` for Android, because each app opens only its own key on a tap. No argument takes a URL or
  Companion app data, and `mode` needs a `destination`. It is sent as the Companion app's legacy
  per-phone action `notify.<notify>`, a service call outside the frozen table, through a facade of its
  own (`PhoneHa`). It is a household write: scope `household:write`, the `household_write_per_minute`
  bucket, refused in a tainted session before anything leaves, and audited with no text. Nothing of the
  note, the person or the phone reaches the audit trail, a log line, a span or a metric; a new log event,
  `household.phone.sent`, has no field. A note whose link or push would be too long is
  `refused / invalid_arguments` with words of its own ("That's too long to send to a phone."), never cut,
  and a text whose first word holds `_` or is `TTS` (a Companion app command) is refused. So is a text,
  title or destination holding `{{`, `{%` or `{#`: a Home Assistant before 2024.10 renders a notify
  action's message and title as a template. UNVERIFIED: only run against the in-memory Home Assistant,
  never against a real phone or a real Companion app.
- **contract** `act` can now `mute` and `unmute` a media player that cannot mute. Such a player takes a
  volume (VOLUME_SET) but does not say VOLUME_MUTE. Home Assistant's Apple TV integration is one case: on
  a HomePod or an Apple TV, `volume_mute` fails. On such a player, `mute` is `media_player.volume_set` to
  0, and the server remembers the volume the player had just before. `unmute` sets that volume back and
  forgets it. No volume is remembered when the server never muted the player, has restarted since, or
  found no volume at the mute. Then `unmute` sends that player nothing, and the other targets go ahead:
  the answer names it in `detail.volume_unknown`, new in the `ok` and `partial` shapes and in a dry run,
  and says "Done, but I don't know what volume one of them was at. Tell me a volume.". With nothing else
  left to send, the request is `refused / volume_unknown`, a new reason that says "I don't know what volume
  it was at. Tell me a volume.". A confirmation asks only about the targets that are sent something. The
  verdict rule `volume_unknown` is new too. The server remembers 64 players, in memory only, and drops the
  oldest; a new log event, `muting.remembered` (`outcome`, `entity_count`), says what each run did to that
  memory, and never names a player. Such a `mute` and `unmute` are decided as `set_volume` is: a key alone
  needs a `set_volume` clamp, else the witness (`no_clamp`). The clamp also bounds the volume set back, and
  its `stated_maximum` never applies to it. A player that can mute still gets `volume_mute`, so one request
  over a room may send both services. `undo` puts back such a `mute` with an `unmute` of the volume it
  read itself before the mute, as for `set_volume`, even after another client has unmuted the player; it
  puts back such an `unmute` with a `mute` or the old volume. No service was added: `volume_set` was
  already in the table. `policy_explain` on the operator mount reads the same memory;
  `haso-mcp policy-explain` has none. `docs/CONTRACTS.md` sections 1, 3.1, 3.2 and 8 and
  `docs/TELEMETRY.md` section 3 say all this. In Elm Cottage the kitchen speaker now says VOLUME_MUTE,
  and a new lounge speaker cannot mute. The golden reach list gains six lines for it, each checked by
  hand, and none of them is `volume_mute`. The new reason raises the test ceiling on
  `haso_tool_refusals_total` series from 1,100 to 1,120. UNVERIFIED against a real Home Assistant and a
  real HomePod or Apple TV: only the in-memory house has been muted this way.
- **contract** A routine of policy.yaml may carry `ask`: a question the server asks before EVERY run of it,
  after a wake word and with nothing playing too, through `run_routine` and through a sentence that names
  the routine. One line of 1 to 100 characters, by the rule of `about`, that holds a letter or a digit. On a
  key-alone routine it is a SOFT confirmation (`soft_confirmation_required`) whose question is the `ask` in
  place of "Shall I go ahead?", and ONE question when no wake word or media playing would ask as well; a yes
  runs it once, a no or silence runs nothing. On a routine that needs the button the WITNESS round says the
  `ask` before the press prompt, with a full stop after an `ask` that ends in no punctuation mark; a yes
  never stands in for the press. It adds a question and lowers no tier, so the reach list is unchanged;
  `policy_explain` shows a key-alone routine that asks as `needs_confirmation`, `soft`. It counts through
  `serial` and is not part of the policy hash, since the restart a new question needs drops every pending
  challenge. Elm Cottage gains the routine `restart_home_assistant`, which asks "Restart Home Assistant? The
  house will be offline for a minute or two." and needs the button. UNVERIFIED: no real voice node has
  spoken a routine's question yet.
- Security: OpenTelemetry is raised to 1.46.1 in `uv.lock`, and `pyproject.toml` asks for 1.45.2 or later
  (GHSA advisory: `opentelemetry-api` 1.45.1 and earlier parse a crafted `traceparent` in quadratic
  time). haso-mcp was not reachable through it: the outermost middleware drops `traceparent`,
  `tracestate` and `baggage` from `_meta` before the MCP SDK extracts trace context, and only after the
  key check. Since 1.46 the SDK logs a span processor's exception itself instead of raising it.
- The documents are rewritten in plain, shorter sentences, with lists for steps and cases; no rule, number
  or name changed. The README starts with what the server is for and a five-minute demo, and a new page,
  `docs/SECURITY-MODEL.md`, says whom the server defends against and what it does not protect.
- A demo with no Home Assistant: `haso-mcp-demo tour` walks through the rules (a key alone, a WITNESS action
  confirmed by a button, NEVER, taint, no existence oracle, the read-only operator mount, the audit trail)
  in a few seconds, against Elm Cottage, the fictional test house, behind the real server.
  `haso-mcp-demo serve` serves that house on 127.0.0.1 for an MCP client of your own. It is the package
  `haso_demo`, which nothing in the server imports (a new import contract, `nothing-imports-the-demo`).
- `uv.lock` is committed, and CI installs with `uv sync --locked`, so every run uses the versions that
  were tested; `docs/RUNBOOK.md` installs a server from it with `pip install --require-hashes`. The MCP
  SDK is capped to the minor version tested (`mcp>=2.3,<2.4`): haso-mcp leans on its bearer, scope and
  state-seal checks.
- **contract** Security: `/metrics`, which needs no key, no longer names clients or counts confirmations.
  `haso_challenges_total`, `haso_challenge_wait_seconds` and `haso_witness_evidence_total` are gone: when
  people confirm or press a button says when they are at home, and their log events (`challenge.*`,
  `witness.evidence.*`) and the span `challenge.wait` keep all of it. `haso_outbox_depth` is the total for
  every client together, `haso_key_days_until_expiry` the soonest of every client's figure (the warning
  `keys.expiring` still names the client), and `haso_node_hellos_total` lost its `client_id` label. A metric
  label can now only be an enum or a bool. An alert or dashboard that read a removed series or the
  `client_id` label needs changing.
- **contract** Security: a household read (`agenda`, `notes_search`, `notes_read`, `todo_list`) that carries
  no usable turn claim is `refused / tainted_session` while household.yaml's `reads_taint` is on, the
  default. Before, it was answered and tainted nothing, since there was no session to mark, so a client that
  left out `_meta` put third-party text in front of a model whose next `act` looked clean. voice-node sends
  the claim with every call, so it is not affected.
- **contract** Security: a live WITNESS challenge is replaced only by a request of the same session. Before,
  the newest request of a client always won, so a second holder of the same key (a copy, or the rotation
  twin) could send its own request while a person walked to the button, and the press confirmed that one
  instead. Now any other request of that client, from another session or with no usable turn claim, is
  `refused / challenge_mint_limited` until the press or the deadline (45 s by default). Changing one's mind
  in the same conversation still replaces the question at once.
- **contract** Security: the policy engine checks scope BEFORE size. A request with any target outside the
  caller's scopes, a group light's members included, is now `miss / no_match` before anything is counted;
  before, a group of twelve or more lights named beside one more id answered `too_many_targets` when that id
  existed and `no_match` when it did not, which told a key what exists outside its reach. A selector that
  matches more than the cap OUTSIDE the scope ("every light", from a node that reaches one room) is now
  `no_match` too, not `too_many_targets`. Inside the scope nothing changes. `policy-explain` still shows
  every target's verdict.
- **contract** `find` answers a search that matches nothing with `ok`, no `say` and `{"entities": [],
  "total": 0, "truncated": false}`, instead of `miss / no_match` and "I couldn't find anything like that.": a
  node speaks a `say` at once, so a speaker said that line and then, once its model had searched again, the
  answer. `no_match` stays for `act` and `query`. What the key may not read still looks exactly like what
  does not exist. And `find` leaves the filler words `my`, `your`, `our`, `the`, `a`, `this`, `that`, `of`
  and `host` out of the words it must find, so "your IP address" finds an "IP Address" sensor; a name that
  holds one of them still matches as it was said.
- **contract** The operator mount's attribute allow-list gains `rssi` and `signal_strength`, a device's Wi-Fi
  or radio signal, so `entity_get` can say why a device drops off the network. A text value is masked as any
  is; an IP or MAC address is still dropped, and a tracker, person or phone app's entity is still not served
  at all, its signal included. The voice mount is unchanged: its reads carry no attributes.
- **contract** Spoken forms: `find`, `query`, `weather` and `agenda` give each measured value, moment and length
  of time its WORDS beside it, in a new object `spoken` from the name of a field to that value said aloud, for a
  voice model to say as given instead of composing it (told `06:58`, a model said "seven minutes to seven").
  British English: "twenty-one and a half degrees" (to the half degree), "forty-eight per cent", "one thousand
  two hundred and fifty watts", "an hour and a half", "two minutes to seven in the morning", "midday", "tomorrow
  at ten past midnight", "Sunday the sixth of December". No value or other field changes, and `spoken` is left
  out where nothing has words: a number with no unit or a unit the table does not know, and a time or day while
  the house's time zone is unknown. The words of a language live in one module
  (`src/haso_house/domain/spoken_en_gb.py`). New optional policy.yaml key `spoken: {language, timezone}`:
  `language` is `en-GB` (the default) or `none` (no `spoken` anywhere); `timezone` is the zone times and days are
  said in, by default `weather.timezone`, and with neither no time or day is worded. A forecast says its times in
  `weather.timezone`, the agenda its events in `calendar.timezone`. The descriptions of the four tools now end
  "Where a value has words under `spoken` beside it, say it in those words." Counts through `serial`, not part
  of the policy hash.
- **contract** `save_scene` replaces a scene of the same name only when the caller may see it (it may read
  every light of it the house still has), or when the house has none of its lights left. A name held by a
  scene the caller may NOT see is `refused / name_taken`, and nobody is asked: before, the question "Shall I
  replace cooking time with the Lounge as it is now?" told a key of a scene it may not see, and a yes
  overwrote another room's scene, which that room's node then lost without a word. `name_taken` now says
  "That name is taken. Choose another.", whatever holds the name.
- `haso-mcp scenes delete` writes its `scene / deleted` record into a trail it rotates at the server's own
  `audit_max_mb` and `audit_keep_files`. It used the defaults (50 MB, five files), so on a server that keeps
  more, one deletion from a dashboard could rotate early and delete the older audit files the server keeps.
- **contract** Agent scenes: "save this as date night" to a speaker keeps how the lights of one room look, and
  "date night" later sets them so again. Opt-in with the new policy.yaml key `agent_scenes: {max_scenes: N}`
  (1 to 40; absent, the default, keeps none and lists neither tool). They are PRESETS this server keeps in
  `agent_scenes.json` of `data_dir`, written whole (a temporary file, flushed, renamed, the directory flushed)
  under a lock it shares with the command line, and never Home Assistant scenes: a voice node still creates or
  edits no scene, script or automation, and the frozen table is still nineteen pairs. The new tool
  `save_scene` (`{name, area?}`, scope `house:act`) keeps the lights of ONE area, the caller's room unless it
  names one: those the key may read, never a group, at most the key-alone cap of them (`too_many_targets`
  otherwise), each as Home Assistant reports it (on or off, brightness, a white or a colour), every number
  inside the owner's clamps. The name is made a phrase as the vocabulary makes one (`invalid_arguments` if it
  cannot be, or is longer than 40), compared as routines' names are: a routine's is the new reason
  `name_taken`, another scene's is REPLACED, keeping its id. EVERY save asks first, wake word or not ("Shall I
  save the Lounge as date night?", "Shall I replace date night with the Lounge as it is now?"), as a soft
  confirmation bound to the lights and to what the question named (`policy_changed` when they changed before
  the yes); a tainted session is refused; a new scene beyond `max_scenes` is the new reason `too_many_scenes`,
  a file that cannot be written the new reason `store_unavailable`. The new tool `run_scene`
  (`{scene, idempotency_key, dry_run?}`) runs one by name, and a sentence that names WHOLE a scene the speaker
  may see is planned as that run on the fast path, still as `handle_utterance` (a routine's name wins). A run
  is the new proposed work `SceneRun`: `act` on each light the house still has, judged by the engine part by
  part (scope, NEVER, labels, clamps, the colour opt-in), the strictest part's tier for the whole, so a scene
  can never do what its lights could not be told directly; lights the house lost are said ("Done, but 1 of
  those lights isn't there any more."), and a scene out of reach is `no_match` as an unknown one is. A client
  SEES a scene (in `run_scene`'s description, in quotes; in `house://vocabulary`, after the routines; on the
  fast path) only when it may read every light of it the house still has. The owner lists and deletes them,
  offline and as the service's user, with the new commands `haso-mcp scenes list [--json]` and
  `haso-mcp scenes delete ID`: what a house's dashboard runs, with no model in between; a voice key cannot
  delete one. The server reads the file at start and whenever it changed (every 5 s), and tells listening
  nodes to list their tools again (`notifications/tools/list_changed`). The audit record gains the kind
  `scene` (events `saved`, `replaced`, `deleted`) and the field `scene_id`, also on the DECISION of a run; no
  record or log line holds a scene's name, and a sentence that named one keeps neither its text nor its
  digest. New log events `scenes.loaded`, `scenes.saved` and `scenes.store.failed` (error), the field
  `replaced`, and the fast-path outcome `scene`. `policy_explain` explains a sentence that names a scene as
  its run (`scene` in `detail`). `docs/CONTRACTS.md` sections 1, 2, 3, 3.1, 3.2, 4, 8, 9, 10 and the new 13,
  `docs/TELEMETRY.md`, `docs/ARCHITECTURE.md` section 14 and `docs/RUNBOOK.md` section 13 say so. Elm
  Cottage keeps up to 20. UNVERIFIED against a real Home Assistant, real lights and a real voice node.
- **contract** A sentence that gives lights a colour or a white is planned on the fast path, as `set_light`.
  Home Assistant's own `HassLightSet` with a `color` slot ("make the lounge lights red") or a `temperature`
  slot in kelvin was `not_actionable` and went to the node's model; `handle_utterance` now plans it as
  `set_light`, with the brightness it also says, under exactly the rules of `act`: each light sent what it can
  take, a colour behind the button unless policy.yaml opens colours, a white inside its `set_color_temp`
  clamp, and the answer saying what a light could not take. A colour this server does not know (black
  included), or a temperature or brightness that is no number, is still a silent miss: a plan is the whole
  sentence or nothing. A `HassLightSet` with a brightness alone is `set_brightness`, as before.
  `docs/CONTRACTS.md` section 3.1 says so. UNVERIFIED against a real Home Assistant's recogniser: only the
  scripted one has filled those two slots.
- **contract** Lights get a colour and a warm or cool white, and a mood is one call per group of lights. `act`
  could switch and dim, and nothing more, so "set up something romantic" was out of a voice model's reach. The
  new action `set_light` takes a new argument, `light`, with any of `brightness` (percent), `color_temp` (kelvin,
  or `warm` 2700, `neutral` 4000, `cool` 6500) and `color` (a CSS colour name in any case and spacing, or
  `#rrggbb`; never black); it takes no `value` or `unit`, and `light` goes with no other action. Each light is
  switched on and sent only what its `supported_color_modes` can take: a colour only in a colour mode, never
  to a light that can only change its white; a white in `color_temp` or a colour mode; a brightness in any mode
  but `onoff`; the brightness alone where the modes cannot be read. Given a colour AND a white, colour lights
  take the colour and white ones the white. What a light could not take is not refused: it is named in the new
  `detail.left_out`, and the answer, `ok`, SAYS so in a fixed sentence that counts and never names ("Done, but
  1 of those lights can't take the colour."). Every part is still held to its range, sent or not: a brightness
  outside 0..100 or a white outside 1000..10000 kelvin is `unsupported_action`. Fail closed, as numbers are: a
  white needs a clamp to run on the key alone (the new clamp action `set_color_temp`, which is no action of
  `act`; a `set_brightness` clamp now bounds a look's brightness too), and a colour needs the new policy.yaml
  key `colors: {key_alone: true}`; a file that says neither puts both behind the witness, with the existing
  verdict rule `no_clamp` and the new one `witness_color`. A light that is SENT neither needs neither. NEVER,
  scopes, labels, entity caps and taint hold a look as any action; a light labelled `haso_witness` keeps its
  colour behind the button. `light.turn_on` may now carry `color_temp_kelvin` and `rgb_color` (never both in
  one call); the frozen table is still nineteen pairs. `undo` puts back a light's colour or white as the light
  reported it (`color_mode`), or switches it off again; a lit light that reported no mode is `not_undoable`.
  `policy_explain` takes `light` and answers `left_out`; `haso-mcp reach` asks `set_light` part by part and
  prints `[2200..6500]` beside a white a key reaches alone and `[any colour]` beside a colour, and refuses to
  list a white with no clamp. A clamp's `action` that names no clampable number is now refused as "must be
  one of set_brightness, set_color_temp, ...". Elm Cottage's lights report realistic colour modes, and its
  policy opens colours and keeps a white between 2200 and 6500 kelvin, which adds 8 lines to the golden reach
  list (12 to the all-lights one): reviewed line by line. `docs/CONTRACTS.md` sections 1, 3.1, 3.2 and 8 say
  so. UNVERIFIED against a real Home Assistant and real lights: only the in-memory house has taken a look.
- **contract** household.yaml takes `reads_taint`, true by default and a YAML boolean only. A household read
  that succeeds taints its session, which ends house control and the three household writes in that
  conversation; with `reads_taint: false` it leaves the session as it found it, at the owner's word. Only
  that rule changes: a session tainted by anything else (the client's own claim, as after a web page; an
  unusable claim; an announcement; a mirror that had to forget) is refused exactly as before, and
  everything the mount returns still says `"untrusted": true`. The six tools that read or write tell a
  model which rule holds, so that what it refuses, it refuses for the server's reason: with the default
  their descriptions are as they were (a read "ends house control for this conversation"); with `false`,
  `agenda`, `notes_search` and `todo_list` say that reading does not end house control, and
  `notes_append`, `todo_add` and `todo_done` that reading does not stop them and that they are still
  refused once the conversation has taken in untrusted content from elsewhere, such as a web page or an
  announcement, or when the house cannot tell whether it has: never that one cause alone refuses them. A
  household.yaml without the key serves what it served before. A client that refused the to-do writes
  itself after `todo_list`, as `docs/CONTRACTS.md` section 3.3 asked, is asked to only while household
  reads taint, and to be configured to match when they do not. `docs/CONTRACTS.md` sections 3.3 and 12,
  README.md, `docs/ARCHITECTURE.md` sections 7 and 12, `docs/RUNBOOK.md` sections 6 and 11 (change the node
  in the same step), `docs/MAINTAINING.md`, `docs/TELEMETRY.md` (`taint.raised`), the walkthrough and the
  example household.yaml say so, and what it costs: whoever can write into a listed calendar, a note, the
  mailbox or a shared list can then put words in front of a model that goes on to act, within the key's
  reach and tiers.
- **contract** A read-only `location` tool on the voice mount says where the house is, from Home Assistant's
  own configuration, for anything local a person asks about: what is on nearby, how far it is, when the sun
  sets. The server knew no location at all before, and a house that does not ask still gets exactly that:
  the tool is listed only with a new, optional `location` key in policy.yaml, and without it the server
  asks Home Assistant nothing about where the house is. `location.decimals` (a whole number 0 to 5, default
  2: about a kilometre) is how many decimal places of latitude and longitude leave the server;
  `location.place` (optional) is the owner's own words for where the house is, ONE printable line of 1 to
  100 characters with one space between words, answered as written, since Home Assistant's own name for a
  home is often just "Home". Each call is one read of the WebSocket command `get_config` (5 s) through a
  facade of its own, `LocationHa`, which takes nothing from anybody and is no service call; of the
  configuration only the location is decoded (its directories, URLs and components are dropped where the
  reply is read), and the coordinates are rounded before they leave the server. The answer is
  `{"place"?, "location_name"?, "latitude", "longitude", "country"?, "time_zone"?}` with no `say`;
  `location_name` only when it is not the default `Home`, `country` an ISO 3166-1 alpha-2 code and
  `time_zone` an IANA name, each left out when unset or of another shape. The tool takes no argument (any
  is `invalid_arguments`), needs `house:read`, is charged to the `read_per_minute` bucket and audited as a
  `tool_call` record without `text`; it is the owner's data, so it taints no session and, a read, it is
  never refused for taint. Home Assistant down, late, refusing, or answering no latitude and longitude is
  `unavailable / house_unavailable`. Nothing is cached, and no coordinate reaches the audit trail or a log
  line. `haso_ha_requests_total` and `haso_ha_request_duration_seconds` gain the request kind `location`.
  Neither key enters the policy hash: they change nothing a request may do. `location: {}` takes both
  defaults; a bare `location:` (YAML's null) is a load error that says so, since it may as well be keys
  commented out as the defaults meant, and read as absent it would leave the tool off without a word.
  Elm Cottage's policy has the key. README.md, `docs/CONTRACTS.md` sections 2 (which now names `weather`
  too among the calls made inside a turn), 3.1 and 8, the example policy.yaml, `docs/ARCHITECTURE.md` and
  `docs/RUNBOOK.md` section 10 say what the server knows now, and when. UNVERIFIED against a real Home
  Assistant: the shape of the `get_config` reply, and that a non-admin user is served it, are assumed.
- **contract** A sentence that names a routine of policy.yaml WHOLE runs it on the fast path, with no
  language model in between. "Good night" said to a node was a silent `miss` of `handle_utterance`, then a
  turn of the node's model, then `run_routine`: a second or two, and a model call, more than needed.
  `handle_utterance` now looks first whether the whole sentence names a routine: by its id said as words
  (every run of `_ . + -` a space: `good_night` is "good night") or by one of its new, optional `phrases`
  (at most 8 a routine, each one printable line of 1 to 60 characters with a letter or a digit), compared
  after Unicode NFKC and case folding, `’` read as `'`, with every other punctuation mark and every space
  left out ("Goodnight." names `good_night`; "good night everyone" names nothing). For a client whose key
  opens `run_routine` such a call IS that routine's `run_routine` from admission on, under the sentence's
  own idempotency key and digest: charged, decided and confirmed as `run_routine`, so a script is still
  turned on by `run_routine` alone; answered as it (the routine's `say`, `detail: {"routine", "replayed"}`,
  no `intent`); audited as it, with the sentence as the `text` of its `tool_call` record. A key-alone
  routine still asks for a yes without a wake word, a witness routine still waits for the button, and a
  tainted session is refused one after a wake word too: unlike a sentence the house plans, a routine is
  not exempt. Any other sentence, and every sentence of a client the door of `run_routine` turns away,
  goes on as before. A policy.yaml in which two routines share a name or a phrase once compared so is
  refused at load, naming the place; that includes two ids such as `good_night` and `goodnight`, which
  loaded before. `fast_path.planned` and `haso_fast_path_total` gain the outcome `routine` (Home Assistant
  was not asked; which routine is never logged). `policy_explain` explains such a sentence as that
  `run_routine` call, with `routine` in its `detail`. `house://vocabulary` lists no phrase: a phrase is a
  sentence, not a name. Elm Cottage's `goodnight` is also said as "time for bed" and "we're off to bed".
  `docs/CONTRACTS.md` sections 1, 2, 3, 3.1, 3.2, 3.3, 4, 8 and 9 and `docs/TELEMETRY.md` say so.
  UNVERIFIED against a real voice node: only the test-suite's own MCP client has said a routine.
- **contract** A name said in the English plural or singular finds the entity: "turn off the lounge lamps"
  for one called "Lounge Lamp" missed on both paths before, since Home Assistant's recogniser and the
  resolver both knew a name only as written. EXACT FIRST, and lenient only "a bit": `act` and
  `policy_explain` match a `name`, and every tool that takes an `area` matches it, exactly as before, and
  only when nothing is named so, by the singular of both sides, word by word, English rules only (`ies` to
  `y`, `es` after `ss`, `sh`, `ch`, `x`, `z`, any other final `s`; never a word under four letters, with an
  apostrophe or a digit, or ending in `ss`, `us` or `is`). Every entity the singular joins is a target and
  counts toward the caps. A ONE-word name made singular matches nothing when another entity of the room
  (another area, for an `area`) holds that word too: "lights" beside a "Light" and "Under Cabinet Lights"
  stays `no_match`, never the one "Light". The `name` description of the `act` schema says so. `find`
  ranks such a match below every match of the query as it was said. `handle_utterance` asks Home
  Assistant ONCE more, with the words made singular, about an English sentence it did not recognise
  (never one it did, nor a trigger, nor one that says a name the singular would lose, "Garden Lights"),
  and plans from that second answer only when, with no place said, every target is in the caller's own
  room, and no target was reached by a one-word name another entity of its room holds too. This grants
  nothing: policy decides on what was found, and an entity out of scope is `no_match` however it is
  named. New field `retry` (`FastPathRetry`: `not_asked`, `missed`, `used`) on `fast_path.planned`.
  `docs/CONTRACTS.md` section 3 (`handle_utterance`, `act`, `find`) and `docs/TELEMETRY.md` say so.
  UNVERIFIED against a real Home Assistant's recogniser: run only against the doubles.
- **contract** `house://vocabulary` leaves out only an entity its owner hid (`hidden_by: user`). One that
  Home Assistant hid itself (`hidden_by: integration`), such as a member of a light group that hides its
  members or the switch behind a "show as" light, is named again: people still say those names, and the
  list left out the very lights they ask for by name. `docs/CONTRACTS.md` section 4 says so.
- **contract** `house://vocabulary` names no entity of the domains `calendar` and `todo`, whose names may be
  written outside the house (a shared calendar's is), and third-party text must never shape a transcript;
  nor of `event`, `notify`, `image`, `tts`, `stt`, `conversation`, `assist_satellite`, `wake_word` and
  `ai_task`, parts of Home Assistant or of a device that nobody calls by a name. Each was named before when
  it stood in an area within the key's reach. What a key may read has not changed: the house map still
  lists them. `docs/CONTRACTS.md` section 4 says which domains are never named.
- **contract** A read of `house://vocabulary` never waits for the audit trail. The server counts each
  client's executions when it starts and then every 600 s, in a background service of its own, and a read
  orders by the counts in hand. Before, the first read after each ten minutes counted, and waited for the
  trail up to 5 s: on a slow disk long enough for a node that treats the read as a sign of life to call the
  connection lost. A read that came in while that count ran, as when every node reconnects after a restart,
  was ordered without what its node had run, and the node kept that list for ten minutes; a read that was
  abandoned mid-count left the counts unrefreshed for as long. Now the count at start-up comes first, and a
  later one replaces the counts only when it lands. `docs/CONTRACTS.md` sections 4 and 9 say so.
- **contract** `house://vocabulary`: the phrase rule also refuses what is drawn as nothing, which let a line
  look like several words while it counted as one, or carry characters nobody sees. A line may no longer
  hold a default-ignorable character (Unicode's `Default_Ignorable_Code_Point`, listed in
  `docs/CONTRACTS.md` section 4: among them the Hangul fillers, which are letters, the variation selectors,
  which are marks, and the zero-width and direction characters) or an enclosing mark (a keycap), and a mark
  may stand only after a letter, a digit or another mark, never first in a word or after `' - . &`. A reader
  holds every line to the same rule. Before the rule, the server now reads format and default-ignorable
  characters in a name as spaces, as it already read punctuation and symbols: eight words joined by fillers
  are eight words, and the name is left out; an emoji's selector no longer stays behind (a sun before
  `Garden` leaves `Garden`); and a name with a zero-width joiner (an emoji sequence) or non-joiner (Persian,
  for one) is said in parts where it was left out whole. `docs/CONTRACTS.md` section 4 also states the order
  of those steps, as the code has always taken them: NFKC and `’` read as `'` come first, so
  `Kitchen’s Light` is `Kitchen's Light`.
- **contract** A fourth context resource on `/voice/mcp`, additive within contract 1: `house://vocabulary`,
  the names the caller is likely to say, one per line, most likely first. It is a spelling aid for a node's
  speech to text, so that a far, quiet name is written down as the house spells it, and nothing else: never
  evidence of what was said, and never given to a node's chat model, its prompt, its history or a tool call
  (a transcriber that is itself a language model receives it, quoted, as a spelling aid only). It names only
  what the key may read, with aliases: its own area, then what THIS client used most (its own `execution`
  records among the newest 5,000, an `undo` not counted; the trail is read at most once every ten minutes),
  the other areas, the routines (for a key with `house:act` only, each id said as words: `welcome home`),
  then the rest by domain. Never an id, a state or a value, never an `about` or a `say`, never anything the
  household mount holds, and never what another client did. Every line keeps one phrase rule (1 to 48
  characters, 1 to 6 words, letters, marks, digits, spaces and `' - . &` only), at most 150 lines and 3,000
  characters; a name's other punctuation and symbols are read as spaces, and a name that still breaks the
  rule is left out. The read is accounted, refused and answered like the other context reads (scope
  `house:read`, "Unknown resource" for every refusal), and refused, never served empty, while the mirror is
  not synced. No update cue is published for it: a node reads it again on a timer. The household mount
  serves none. The mirror now reads two more fields of the entity registry, `hidden_by` and
  `entity_category`, which only this list uses: a hidden entity, a setting and a diagnostic reading are not
  named. Nothing a request may do has changed, and the key-alone reach list has not moved.
  `docs/CONTRACTS.md` section 4 states the whole contract, section 9 what the server reads of its own trail
  for it. UNVERIFIED against a real Home Assistant (that its registry list carries both fields as the
  scripted one does) and against a real voice node's speech to text (whether the list helps is unmeasured).
- The descriptions of `act`, `find` and `query` say what a missing `area` and `"*"` mean, as the server
  already behaved: `act` and `query` fall back to the caller's own room and look for what a call describes
  there only, `find` searches everything the key may read, and `"*"` is the whole house. For `act` that is
  all or nothing: too many matches are `too_many_targets`, and otherwise one outside the key's scope makes
  the whole call a `miss`. Nothing a call does has changed. `docs/CONTRACTS.md` section 3.1 now says the
  same under `find` and `query`.
- **contract** policy.yaml: a routine may carry `about`, ONE line of at most 100 characters that says what
  it does. Every character is a letter, mark, number, punctuation mark, symbol or space of any width, in
  any script, and nothing else is accepted: no line break of any kind (a YAML block scalar such as `>` adds
  one at its end), no tab or other control character, no format character such as a zero-width joiner or a
  direction mark, and no private-use, surrogate or unassigned code point. The description of `run_routine`
  names every routine policy.yaml declares, in its order: the id and, when given, the `about` in brackets
  (`Routines: goodnight (lights out in every room and the heating turned down); welcome_home.`), and
  nothing else of it, so a client's prompt no longer has to list them and cannot fall out of date. The
  sentences before the list no longer give `goodnight` as an example or say that most routines wait for a
  confirmation, which a policy without that id, or with every routine `key_alone`, contradicts: they ask
  for the id exactly as listed, and say that a routine may wait for one. A policy declares at most 40
  routines, and more is a load error that names `routines`: every one is named to a model, and the longest
  description any policy can produce, with the tool's schema, stays under 8,000 characters. `about` changes
  nothing a request may do and is not part of `policy_hash`. `docs/CONTRACTS.md` sections 3.1 and 8,
  `examples/policy.yaml`, README and the walkthrough say so.
- Documents, packaging and one message, for the day the repository opens; no contract has changed. The
  start-up error for an `otlp_endpoint` without the exporter says how to install the extra FROM THE
  CHECKOUT (`pip install '.[otlp]'`, or `uv sync --extra otlp`): the project is on no package index, and
  the old message named a package to fetch from one. Corrected: what a stolen voice key with
  `household:write` can write (`docs/RUNBOOK.md` section 6 said `voice-inbox.md` and nothing else; it can
  also add to-do items and tick them off), with `docs/MAINTAINING.md` section 5 and
  `examples/clients.yaml`; the two files that still promised a LAN listener (`deploy/addon/config.yaml`,
  `docs/MAINTAINING.md`): loopback only is by design; the summary line of `lint` that README and the
  walkthrough print (4 clients, 19 references); the walkthrough's command for the end-to-end tests
  (`uv run pytest`: a `pip install .` brings no pytest); the status list, which said that no voice client
  had connected. Every comment in a shell block of README, RUNBOOK and MAINTAINING stands on a line of its
  own, and `AGENTS.md` lists its commands in a table: an interactive zsh hands a trailing `#`, and what
  follows it, to the command. Where a document asks for the output of a real Home Assistant, it now says
  to replace names, entity ids and item texts first. `docs/CONTRACTS.md` section 2 says that the prefix of
  the two `_meta` keys is a fixed string. Added: `SECURITY.md`, `[project.urls]`, and on README's first
  screen the status, what support to expect and where to report. The build needs hatchling 1.27 or newer.
  In CI a push no longer cancels the weekly run. The one token-shaped literal of
  `tests/usecases_operator/test_redaction.py` is joined at run time in its rig, as the rig's docstring
  says of all of them.
- Tests and documents only; nothing a client or an operator sees has changed. The five service calls the
  codec writes OUTSIDE the frozen table (`calendar.get_events`, `weather.get_forecasts`, `todo.get_items`,
  `todo.add_item`, `todo.update_item`) are pinned as a SET, read from the source of
  `src/haso_house/ha/commands/`: a sixth fails `tests/domain/test_services.py`, and its docstring says what
  a new pair needs (the contract documents, a changelog entry marked as a contract change, a security
  review). The pinned digest of `policy_hash` stands beside the format number it was made under, so a digest
  that moved under an old number shows in review. `AGENTS.md` is held to 200 lines of at most 120 characters
  by `tests/meta/test_agents_guide.py` again. The repository-hygiene scan reads what git tracks and walks
  the tree only where there is no checkout (a source distribution): a git-ignored local file no longer turns
  it red on one machine and not in CI. Corrected: the help of `haso-mcp policy-explain --action` (the JSON
  holds only `action`, `targets`, `value` and `unit`; an `act` call pasted with its `idempotency_key` is
  refused); what enters `policy_hash`, in `AGENTS.md`, `docs/MAINTAINING.md` and `docs/walkthrough.html` (a
  key of clients.yaml that changes what a request may do; a key of policy.yaml counts through `serial`, so
  not every key a decision reads is in it); two test names that stated a count, and a docstring that counted
  four roles where there are six facades.
- The test suite is a third smaller (4,570 cases to 3,888; 60,960 lines of test code to 53,300) and catches
  what it caught: a small bug was put at every one of 4,917 places of the source that a test outside the
  protected ones runs through; tests of security, end to end, property tests and the tests that keep
  documents true were kept whatever came of it; of the others, those went that catch no bug which the tests
  that stay do not catch as well, unless they were kept for what such a measurement cannot see.
  Afterwards each of the 1,349 bugs that only such tests had caught was put again: every one is still
  caught.
- Documents only; nothing a client or an operator sees has changed. Corrected: the order of the policy
  checks (a clamp is applied before the service table is asked); what `policy_hash` covers, what it leaves
  out and when its format number is raised; that the nineteen pairs of the frozen table bound ACTUATION,
  beside which five calendar, weather and to-do calls are fixed; what the audit trail never records; the
  statement that CI had not run yet (what it found is on the repository's Actions page, not in a
  document); every count of tests (no guide states one any more). Added: in `docs/MAINTAINING.md` what an owner
  changes for each `rule` that `policy-explain` names, and why there is no demo mode; in
  `docs/CONTRACTS.md` a table of contents, the values of `rule`, the numbers of the gate's back-off and
  what a rate limit of 0 does; in `examples/clients.yaml` the rate limits, commented; in
  `docs/TELEMETRY.md` the steps for a new name. `AGENTS.md` names `weather` as the sibling of a tool that
  reads one entity, and the tests that fail first. CI runs ONE job for a push (Python 3.12), and both
  Pythons once a week.
- **contract** Unused names are gone from the two packages; nothing a client, an operator or a log
  reader sees has changed. `haso_house.domain` no longer exports `HEARTBEAT_INTERVAL_S` (the 30 seconds
  between two `node_hello` calls are the node's to keep, `docs/CONTRACTS.md` section 3) or
  `EnvelopeFormatError`, which went with `ToolEnvelope.from_wire`: the server writes envelopes and never
  reads one. `CallContext` has no `received_at` (a use case takes the time from its own clock).
  `record_within`, `record_all_within`, `AnswerMemory` and `PrometheusMetrics` lost an option no caller
  set (`limit_s`, `window_s`, `registry`): the values are the constants `AUDIT_WRITE_LIMIT_S` and
  `REPLAY_WINDOW_S`, and a registry of its own. `ActuationDeps.limits` has no default, and the double
  `FakeCalendarSource` no longer keeps the windows it was `asked` for.
- **contract** Shopping and to-do lists on the household mount: three tools, and the household.yaml key
  that switches them on, `todo: {lists: [{entity: {domain: todo, platform, unique_id}, name}], default?}`
  (1 to 8 lists; `name` is the owner's short lower-case word for a list and the ONLY thing a caller picks
  one by; `default` is the first list when left out). WITHOUT the key the tools are not listed and answer
  as any unknown tool; `lint` reports a reference that does not resolve to exactly one `todo` entity.
  `todo_list(list?)` (scope `household:read`, the `read_per_minute` bucket) answers the open items of one
  list, summaries only, at most 50 of 200 characters, `truncated` when more: `{"untrusted": true, "list",
  "items": [summary]}`. `todo_add(item, list?)` and `todo_done(item, list?)` (scope `household:write`, the
  `household_write_per_minute` bucket): `item` is reduced to one printable line of 1 to 200 characters;
  `todo_done` completes the ONE open item whose summary equals it, ignoring case and outer white space,
  and "not found" and "more than one" change nothing and say so (`miss / no_match`, `{"matches": n}`). A
  `list` nobody configured is `miss / no_match` with `{"lists": [names]}`. No delete, no rename, no due
  dates. Item summaries are text other people may have written: `todo_list` is untrusted content exactly
  like notes and taints the session in the server's mirror; the two writes are refused with
  `tainted_session` once tainted, so a poisoned item cannot have itself copied or ticked. Home Assistant's
  `todo.get_items` (`return_response`), `todo.add_item` and `todo.update_item` (status `completed` only)
  go through a NEW facade, `TodoHa`, which takes WHICH configured list, the item text and, to complete, an
  item it read itself: no domain, no service, no entity id. They are NOT in the frozen table of actuating
  services (nineteen pairs, as before) and never pass the executor. One `tool_call` audit record per call,
  whose `text` is `<list name>: <item>` (`todo_list`: the list's name), handled as a dictated note's text
  is; no item text and no list name in any log line or metric. NEW in the code: the requests
  `GetTodoItems`, `AddTodoItem`, `CompleteTodoItem`; the log events `household.todo.read`,
  `household.todo.added`, `household.todo.completed`; the telemetry label values `request="todo_items"`,
  `"todo_add"`, `"todo_complete"` and `tool="todo_list"`, `"todo_add"`, `"todo_done"`. 23 tools on 3
  mounts at full configuration. UNVERIFIED against a real Home Assistant, the shape of the
  `todo.get_items` response above all (assumed: `{"response": {<entity id>: {"items": [{"summary", "uid",
  "status"}]}}}`; rows that cannot be read are skipped, an envelope that cannot be read is
  `unavailable / house_unavailable`). `docs/CONTRACTS.md` sections 3.3, 9 and 12, `docs/RUNBOOK.md`
  section 11.
- **contract** A read-only `weather` tool on the voice mount (scope `house:read`, the `read_per_minute`
  bucket, one argument `when`: `now | today | tomorrow | week`), and the policy.yaml key that switches it
  on: `weather: {entity: {domain: weather, platform, unique_id}, timezone?: UTC}`. WITHOUT the key the
  tool is not listed and answers as any unknown tool; the key is part of the policy hash (format 5), and
  `lint` reports a reference that does not resolve. The weather is Home Assistant's OWN weather entity: the
  server calls no weather service and knows no location. The current weather is the mirror's state; a
  forecast is `weather.get_forecasts` with `return_response` (hourly for `today`, daily for `tomorrow` and
  `week`, none for `now`), bounded at 10 seconds, through a new read facade (`WeatherHa`) that takes a
  forecast KIND and nothing a caller could aim: no domain, no service, no entity. It is a READ: the frozen
  table of actuating services stays at nineteen pairs, and it never passes the executor. What the provider
  sent is untrusted: `detail` holds typed fields only (`{"when", "now": {condition, temperature, humidity,
  wind_speed}, "units": {...}, "forecast": [{time, condition, high, low | temperature, precipitation,
  precipitation_probability, wind_speed}]}`), a condition outside Home Assistant's fifteen words is
  `unknown`, a number outside its range and a unit outside a fixed set are left out, at most 24 hourly or
  7 daily entries, and NO text of a provider is ever passed on, so the read does not taint the session and
  has no `say`. What cannot be read now (no one entity behind the reference, an unavailable entity, a
  failed, late or unreadable forecast) is `unavailable / history_unavailable`, never an error. The
  `tool_call` audit record carries `when` under `text`; no weather data reaches the trail or a log line.
  NEW in the code: the request `GetWeatherForecast`, the port `WeatherReader`, the telemetry label value
  `request="weather"`. 20 tools on 3 mounts at full configuration. UNVERIFIED against a real Home
  Assistant, the shape of the `weather.get_forecasts` response above all (assumed: `{"response":
  {<entity id>: {"forecast": [row]}}}`, rows with `datetime`, `condition`, `temperature`, `templow`,
  `precipitation`, `precipitation_probability`, `wind_speed`). `docs/CONTRACTS.md` sections 3.1 and 8,
  `docs/RUNBOOK.md` section 10.
- **contract** A speaker with no confirm button ASKS about many things at once, where it used to refuse.
  New policy.yaml key `limits.many_without_witness: ask | refuse`, default `ask`, part of the policy hash
  (its format is 4; any other word is a load error that names the key). It concerns ONE case: only the
  COUNT of a call asks for a witness (more than the key-alone cap in force, at most the witness cap, never
  more than 32, every target by itself key-alone) AND the calling client has no `witness` set up. `ask`: a
  SOFT confirmation through the existing machinery (same kind, deadline, single use, binding to client,
  tool, arguments digest and policy hash), whose prompt is "That's 11 things at once. Shall I go ahead?";
  after the yes the call runs at KEY_ALONE and is audited as a soft-confirmed action is. No wake word AND
  the count is still one question, in the count's words. `refuse`: `witness_unavailable`. UNCHANGED: a
  client that has a witness needs the press; a `haso_witness` label, a witness-tier service or routine,
  the witness scope and a missing clamp never take a spoken yes; above the witness cap is
  `too_many_targets`; a tainted session is refused before any challenge; NEVER, clamps, scope, the service
  table, the rate limits and the mint cap. `undo` of such an action is an ordinary action on the same
  entities, so it is asked about too. A yes is the CLIENT's own answer: it stops a misheard sentence, not a
  stolen key, for which `witness_max_entities` is the limit that holds (`docs/RUNBOOK.md` "Choosing how
  many entities one request may touch"). `haso-mcp reach` says per client with no witness `more is asked
  about, up to N after a yes (no witness is set up)` or `more is refused (no witness is set up)`.
- **contract** `witness_unavailable` says WHY, in fixed templates with whole numbers only (the reason code,
  the tier and the audit record are as they were; `docs/CONTRACTS.md` section 1 lists the sentences). No
  witness set up and only the count in the way: "That's 11 things at once. From here I can do up to 6 at a
  time." No witness set up and anything else asks for one: "That one always needs a confirm button, and
  none is set up for this speaker." A witness that IS set up and cannot be seen keeps "That needs the
  confirm button, which I can't see now.", which stays the `DEFAULT_SAY` of the reason.
- **contract** A tool that can do nothing is not listed: with no routine in policy.yaml, `run_routine` is
  left out of `tools/list` on the voice mount, for every key, and a call to it is answered "Unknown tool"
  (JSON-RPC `-32602`) like any undeclared name. A model that was shown the tool called it with a routine it
  had made up. With at least one routine the listing is as before (19 tools on 3 mounts).
  All three: UNVERIFIED against a real Home Assistant and a real voice node (the in-memory ones only).
- **contract** The two entity caps are the owner's. policy.yaml takes
  `limits: {key_alone_max_entities: 6, witness_max_entities: 12}` (the values that were fixed in the code are
  the defaults): how many entities ONE call may touch on the key alone, and at all. Bounds in the code:
  `key_alone_max_entities` 1 to 32, `witness_max_entities` from that value up to 64; a value outside them, a
  witness cap below the key-alone cap (also: a key-alone cap raised above 12 with no witness cap written) or
  a number that is not whole is refused when the file loads, by its key and its bound, and `lint` reports it
  like any policy error. clients.yaml takes `key_alone: {max_entities: N}` (1 to 32), which only LOWERS the
  policy's cap for that client; a value above it fails the load of the whole file, at start-up and on a
  reload (the file of before stays in force). Why: a room speaker with no confirm button could not switch
  off a room of more than six lights, ever ("That needs the confirm button, which I can't see now."). A
  larger cap puts nothing new within a key's reach: the same entities, in fewer requests
  (`docs/RUNBOOK.md` "Choosing how many entities one request may touch"). What is counted is unchanged and
  now stated with an example: a group light is its members, each ONCE, so a room of nine bulbs, two groups
  of those bulbs and two more lamps is eleven. Scope, NEVER, `critical_power`, `haso_witness` and the
  clamps are judged on every member as before. With it: `policy_hash` covers both caps and a client's own
  (its format is 3, so every hash differs from the one an earlier build wrote for the same decision);
  `refused / too_many_targets` names the cap IN FORCE in `detail.limit`; the DECISION audit record has the
  new field `entity_count` (what was counted, where `entity_ids` stays what was asked for); `haso-mcp reach`
  says per client `at most N in one request (M with a witness)` on standard error, and its list is
  unchanged. Written-out ids: the `act` schema's `maxItems` is 64 (was 12), the highest cap a policy can
  state, and more WRITTEN ids than the cap in force are `refused / too_many_targets` (was
  `invalid_arguments`), decided before the house is asked so that a padded list cannot tell whether an id
  exists. `ApprovedAction` itself now refuses a set above 64 (32 on the key alone) where it refused above
  12 (6): the caps in force are the engine's to apply. The worst run grows with the witness cap, 10 seconds
  for every four entities (`docs/CONTRACTS.md` section 5). UNVERIFIED against a real Home Assistant (the
  in-memory one only). `docs/CONTRACTS.md` sections 3, 7, 8 and 9.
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
  (`node_hello`, the outbox resource and its item, the cue, `outbox_ack`) is unchanged. This closes what
  was open: a Home Assistant on another machine can now make the house speak, and the server
  still listens on loopback only. UNVERIFIED against a real Home Assistant (the in-memory one only).
  `docs/CONTRACTS.md` section 6, `docs/RUNBOOK.md` section 9.
- `ha_url` over `ws://` to another machine is now REFUSED at start-up, where it used to be a warning: the
  token would cross the network unencrypted on every connect. `ha_allow_cleartext: true` accepts that on a
  network you trust, and the server then still warns (`ha.link.cleartext`). `docs/RUNBOOK.md` section 8 says
  how to give a Home Assistant on the home network a certificate without touching what else talks to it.
- Loopback only is the project's security posture, not a limit of this version: the server binds to the
  loopback address and refuses any other, and README and `docs/ARCHITECTURE.md` section 11 list a LAN
  listener, TLS termination, a relay and an app of its own as NOT planned. (Who may ask was decided again
  later: see "A person's phone may ask" above.)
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
- `docs/walkthrough.html`: the repository in one page for an engineer who has just cloned it, with five diagrams
  (the deployment, the path of one `act` call and where each refusal leaves, the tier decision, the layers, and
  announcements by pull), a filterable table from a change to the files it touches, the four owner-edited files
  annotated, and how to read the trail. It loads nothing from the network. `tests/meta/test_walkthrough.py` fails
  when a path, a command, a key of one of the four files (asked of the real loader), a log event, a metric, a reason
  code, a tool, a count, a printed example file or the list of strict expected failures on the page is no longer
  true of the code; the repository-hygiene scan now reads `.html` files too.
- `AGENTS.md`: the page to read first when changing the code (commands, the package map with each package's
  test directories, the request flow, what to touch for each common change and which tests pin it, the gates,
  the invariants), routing into the other documents, in at most 200 lines of at most 120 characters.
  `tests/meta/test_agents_guide.py` fails when it outgrows that, names a path, a test, a heading, a make
  target, a command, an import contract or a code name that does not exist, states a number of services or of
  import contracts the code does not have, leaves a directory of `tests/` unmentioned, or disagrees with the
  package directories under `src/`. What differs in the MCP SDK 2.x, the `2026-07-28`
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

### Fixed

- **contract** A key of the settings FILE in any other spelling than the documented one is refused at
  start-up, as `docs/CONTRACTS.md` section 10 always said of an unknown key. `Bind_Port: 9000` was taken
  for `bind_port`, and the keys `_env_file`, `_secrets_dir`, `_case_sensitive`, `_env_prefix` and
  `_cli_parse_args` were accepted in silence (`_env_file` made the server open the file it named). All of
  them are now `Extra inputs are not permitted`, naming the key and never its value. The settings are a
  plain pydantic model and `pydantic-settings` is no longer a dependency. `HASO_MCP_*` variables are read
  as before.
- **contract** A call SENT AGAIN because its answer was lost is no longer asked about again. The promise of
  `docs/CONTRACTS.md` section 3 (same client, idempotency key and arguments within 60 seconds: the stored
  result, and nothing is called) held only for an action a key may do alone, because the replay memory sat
  in the executor, behind policy. For a confirmed action the person was asked to say yes, or to press the
  button, for something that was done; on the fast path a repeated "pause" was recognised on a speaker
  that was already paused and read as a `miss`. Now an ANSWER MEMORY (`src/haso_house/usecases/answers.py`)
  is looked at at the start of the one actuation path (`act`, `handle_utterance`, `run_routine`, `undo`),
  AFTER admission (suspension, scope and the rate limit apply and are charged as before) and BEFORE
  anything is resolved, recognised, put to policy or asked. It holds the final answer of a call in which
  something EXECUTED, keyed by client and idempotency key, for the executor's own 60 seconds, in memory
  only, at most 256 answers. What a client sees: the first answer with `detail.replayed: true`, in every
  tier. What the trail shows: the `tool_call` record, with the NEW optional field `replayed: true`, and no
  second `decision` or `execution` record (before, a replay of a key-alone action wrote a second
  `decision`). The log line `tool.call.finished` has the new field `replayed`. CHANGED for a client that
  REUSES a key for another call (which section 3 never allowed): `idempotency_conflict` now comes at
  once and in every tier, before policy and before any question; it used to come only once the second
  call had been approved. A refusal, a miss, a run in which nothing executed and a dry run are never
  stored, and a dry run is never answered from memory. The executor's replay book stays as the last guard
  against a second run. Moved, unchanged: the functions that build the path's answers went from
  `usecases/actuation.py` (which was at the 500-line cap) to the new module.
- **contract** A SECOND witness press a few seconds after the first is no longer dropped in silence. The
  rule that a confirm button must have rested in `off` for 10 seconds before its press counts is now a
  2-second DEBOUNCE (`MIN_SETTLE_S = 2.0` in `src/haso_house/witness.py`, a constant, not a setting): it
  still defeats contact bounce, a chattering wireless button and a held one. Everything else about the
  evidence is as it was: an off-to-on edge of the pinned entity, of LOCAL origin, confirmed against the
  live state, strictly after the mint and before the deadline, each edge for at most one challenge; so a
  press made for one challenge still cannot confirm another. NEW: a press that ONLY the debounce rejects,
  inside the window of that client's open challenge, leaves the challenge exactly as it was, ends the held
  round at once, and that one round's `say` is "Press once more." in place of the prompt, once in the life
  of the challenge (`docs/CONTRACTS.md` section 5 says what a client does with it: speak a later round's
  `say` when it differs from the first round's). The label value `verdict="not_settled"` of
  `haso_witness_evidence_total`, and of the log line `witness.evidence.rejected`, is now `debounced`; the
  debounce is judged LAST, after the live-state check, so a forged event is `unconfirmed`, never a press
  to repeat. A long-poll that such a press ended reports `outcome="press_again"` (new value) on
  `haso_challenge_wait_seconds` and the span `challenge.wait`. UNVERIFIED against a real button and a
  real voice node.
- The published description of the `weather` tool's `when` says that `week` covers today and the following
  days, day by day, and is the one to ask for a weekend or any day after tomorrow: a chat model asked about
  the weekend called the tool twice (`tomorrow`, then `week`). Words only; `docs/CONTRACTS.md` section 3.

Found by using the running server against a real Home Assistant. Each has a functional test that was red
first.

- After a restart of Home Assistant the mirror kept entity ids as names and a feature mask of 0: a name, a
  feature mask or a device class that arrives with an entity's first real state now makes the mirror load
  again (debounced as registry changes are) while it KEEPS serving. UNVERIFIED against a real restart.
- **contract** `act` by `name` or by `area` alone means the entities the action can act on: a room's
  sensors, `update` and `button` entities and a lamp's same-named `switch` twin are no targets and count
  toward no entity cap (they refused "turn off the kitchen" or pushed it behind the witness button). A scene
  is meant only by its name or `domain: scene`; written-out ids and a written-out domain are as strict as
  before, and a description that matches nothing the action acts on is still refused, never "absent".
  `policy_explain` answers alike. The `act` schema now describes `targets.domain` and `targets.name`
  (descriptions only). `docs/CONTRACTS.md` section 3.
- **contract** One bound for a Home Assistant service call, 10 s (was 4.5 s): a slow hub's late answer is a
  success and is remembered for `undo`, where it was `execution_failed`. The executor's backstop is 11 s
  (was 6 s), so the worst run of twelve dead entities is 35 s (was 20 s), and `docs/CONTRACTS.md` section 5
  now asks a client for a per-request timeout GREATER THAN 40 s (45 is the agreed value; it was 30) and a
  bound on the whole call of `challenge_ttl_s + 30`. A node that keeps 30 s loses only the final answer of
  a run in which entities hang.
- **contract** A target whose state is `unavailable` is a FAILED target (`detail.failed`, `failed_ids`,
  log `error_code: entity_unavailable`) and nothing is sent for it; it was reported as `changed`, because
  Home Assistant accepts such a call and does nothing. `unknown` still runs. `undo` leaves such a target
  out, so the targets that did change stay undoable (one dead lamp made the whole action `not_undoable`).
  The in-memory house no longer lets a dead device obey.
- The fast path plans cover sentences under `HassTurnOn` / `HassTurnOff` (every candidate a cover) as well
  as under `HassOpenCover` / `HassCloseCover`. UNVERIFIED against a real Home Assistant: the test's frames
  are written after the reply shape, not recorded.
- **contract** The challenge-mint cap counts only challenges that were NOT confirmed (declined, expired,
  superseded, abandoned): a confirmed one gives its place back, so a person who says yes, or presses, each
  time is never refused `challenge_mint_limited` for it. `docs/CONTRACTS.md` sections 5 and 7.
- **contract** `undo` tells the truth when a clamp kept the old value away: `partial / some_calls_failed`
  with the `say` "I put it back as far as I'm allowed to.", an empty `detail.failed` and the numbers in
  `detail.clamped`; it said "Undone.". Inside the clamp it is `ok` and "Undone." as before.
- **contract** (additive) A `decision` audit record whose outcome is `needs_confirmation` carries
  `services`: a challenge nobody confirmed left no record of whether a blind was to open or to close.
- **contract** (additive) `haso-mcp insights`: the table has a column for every way a call ends (`partial`,
  `asked to confirm` and `unavailable` are new) and a row adds up to `calls`; the JSON `calls[]` gains
  `partial`, `needs_confirmation` and `unavailable`.
- `haso-mcp insights` counts a sentence the house understood and policy refused as `out_of_scope` under
  "Refusals by reason", no longer under "Fast-path misses" with the advice to add an alias.
- `haso-mcp lint`, `reach` and `policy-explain` write nothing into the server's audit log (they added a
  `config / clients_loaded` record that read like a server reload, and `policy-explain` a `tool_call`).
- `lint`, `reach` and `policy-explain`: a token Home Assistant refuses ends the command at once and names
  `ha_token_file`; after 30 s without a house the line names why the link last went down, and `ha_url`.
  UNVERIFIED against a real Home Assistant (exercised over the scripted transport only).
- A policy.yaml, clients.yaml or household.yaml path that does not exist says "does not exist" (policy and
  household said "cannot be read as YAML, or a key is written twice"); any other read failure names its
  error class.
- **contract** `ha_url`: `ws://localhost...` counts as this machine, like a literal loopback address, and
  needs no `ha_allow_cleartext`; a longer name that starts with `localhost` does not. `bind_host` is
  unchanged (a literal loopback address only).
- `haso-mcp lint` warns of a client anchor the fast path ignores (another area, no area, no device). The
  exit code is unchanged.
- Two runs never overtake each other on one entity: a call takes its turn on its entity when its run
  starts. "All the lights on ... no, not the study" leaves the study light off; the correction used to land
  BEFORE the call still queued in the earlier run, the light ended on, and both runs reported success.
  `docs/ARCHITECTURE.md` section 5.
- **contract** `query` `when_was`: coming back from `unavailable` in the state it left (a radio dropout) is
  not an entry. A lamp switched on at 09:00 whose radio dropped out for a minute at 09:30 came on at 09:00,
  where the answer was 09:31. Asked about `unavailable` itself, the dropout is still found; `how_long_on`
  is unchanged. `docs/CONTRACTS.md` section 3.
- Operator text: a long snake_case object id with a number in it
  (`light.kitchen_under_cabinet_led_strip_2_segment_1`) is no longer masked as a token, so a `system_log`
  row names the entity at fault. Only lower-case words of at most 16 characters joined by `_` are spared:
  a capital, a `-` or one long unbroken run is masked as before.
- Shutdown writes out the admission refusals still tallied (`rate_limited`, `client_suspended`,
  `scope_missing`), as it already did for refused keys: a restart in the middle of a flood no longer loses
  its size from the audit trail.
- `notes_search` and `notes_read` answer `unavailable / history_unavailable` when the notes folder itself
  is gone (a stick pulled, a share unmounted, a folder renamed), as `docs/CONTRACTS.md` section 3.3 says;
  they answered `miss / no_match`, "I couldn't find anything like that.", which a person believes.
- The test double `RecordingTaintLedger` counts a malformed claim as tainted even when it names a session,
  as `SessionTaint` does: use-case tests were kinder than production there.

### Known and open

- A call whose CALLER HUNG UP while its run went on has no final answer for the answer memory to keep, so
  the same call sent again is decided afresh: a key-alone action is answered `detail.replayed: true` by the
  executor as before, a confirmed one is asked to confirm again. Nothing runs twice inside the 60 seconds.
  Keeping an answer for a caller that is gone means building it after the shielded run ends, outside any
  call: not taken here. No test pins it.
- After "Press once more." a momentary button whose `delayed_off` is still running is `on`, and pressing it
  again makes no edge: the person has to wait for it to fall back to `off` (about 5 seconds with the
  `delayed_off` that `docs/CONTRACTS.md` section 5 recommends). The sentence does not say so.
- A REFUSED `decision` record still has no `services`: the engine refuses NEVER and out-of-scope targets
  before it reads the service table.
- The fast path still misses a sentence for which the recogniser lists a light AND its same-named `switch`
  twin ("the whole sentence or a miss"); it falls through to the model, whose `act {name}` now works.
- A service call answered later than 10 s is `execution_failed`, although it may still happen. `undo` counts it
  as done, and puts back what stood before.

What v0.1 has not been verified against is listed in `README.md` under Status.
