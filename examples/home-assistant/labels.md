# Labels that change what voice can do

haso-mcp decides on RESOLVED entities, and three things you set in Home Assistant move an entity from one
tier to another. A fourth, the label `haso_private`, keeps what an entity SAYS to itself. None of them needs a
restart of haso-mcp: it mirrors the registry and resyncs within seconds. Check the result with
`haso-mcp policy-explain` and `haso-mcp reach` (`docs/RUNBOOK.md`).

Labels are made under **Settings -> Areas, labels & zones -> Labels -> Create label**. Give a label to an
entity under **Settings -> Devices & services -> Entities**, select the entity, then **Add label** (or open
the entity, the cog, **Labels**). The server matches a label's ID, which Home Assistant derives from the name
when the label is made, so name them exactly `critical_power`, `haso_witness` and `haso_private`.

A label on a DEVICE counts for every entity of it, and for every entity of its child devices: one label on a
relay with four channels covers all four. A label on an AREA does nothing here, and `haso-mcp lint` warns of one.

A plug SHOWN AS a light is two entities, a `switch` and a `light`. A label on the `switch`, or on the plug's
device, counts for both, and so does an entry under `never` in policy.yaml that pins the `switch`. A label on the
`light` alone counts for the light. Where a GROUP of switches is shown as one light, a label on any of those
switches counts for the light: it cuts the power of them all.

A label on a Home Assistant GROUP counts for every request that goes through the group: "turn off the server
strip" is refused, or asks for the press. Each member, named by itself or with its own room, is judged by its
own labels. So does a sentence about a room the group is not in ("turn off the kitchen", when the group has no
area), and so does `undo`. So label the members, or their devices, as well: `haso-mcp lint` names the ones that a
label or a `never` entry on their group leaves open. A group of more lights than `key_alone_max_entities` (6,
unless policy.yaml says otherwise) asks for the press with no label at all: its members are what is counted.

A SCENE that sets a light labelled `haso_witness` asks for the press as that light does, whoever looked the scene
over, and a scene that sets something labelled `critical_power` is not run at all. Neither label reaches into what
the server cannot see. A SCRIPT is not looked into, neither a ROUTINE's nor the speech script of household.yaml:
what it switches is what you wrote into it, labelled or not. A scene that does not list what it sets, as one kept by
a lighting bridge may not, cannot be judged: once you have listed it, it runs. And a bridge's own ROOM or ZONE light
is one light to the server: it moves every lamp and plug the bridge has there, labelled or not. Label that light too.

| What you set | On what | What it does |
|---|---|---|
| the label `critical_power` | anything whose loss of power hurts: `switch.server_rack`, the freezer's plug, the router's plug | **NEVER.** Refused whenever a request names or resolves to the entity, for every client, operators included, in the policy engine and again in the lowest layer. An audited scene that lists it is not run. The server cannot see inside a script, nor inside a scene that does not list what it sets, as one kept by a lighting bridge may not: a routine, the speech script or such a scene that touches the plug still switches it. Read each one before you list it. |
| the label `haso_witness` | anything a key alone should not move: the lamp beside a sleeping child, an integration's room or zone light that spans the house | **WITNESS.** Every action on it needs a press of the physical button pinned to the asking client, even in that client's own room. A client still reaches the entity only through its scopes in clients.yaml: by area, or because its `witness_scope` NAMES this label (`labels: [haso_witness]`), which reaches the entity wherever it is. Read the paragraph below before you label anything. |
| the label `haso_private` | anything whose STATE is a person's own: the last sentence a speaker heard, a line it was asked to remember, a sensor that says who is at home or in which room somebody is | **NOT READ.** No operator key is served its state, its history or its logbook, and no voice key finds or reads it, unless that client's entry pins it under `key_alone.shared`. It moves no tier: who may switch a thing stays as it is. |
| a device class (**Show as**) | every `cover` | A cover with NO device class is treated as a door: **NEVER**, because a missing attribute must not open a garage. Open the cover's settings and set **Show as** to blind, shade, curtain, awning, shutter or window, and it becomes **WITNESS**. `garage`, `door` and `gate` stay NEVER by design. `haso-mcp lint` lists every cover that still lacks one. |

`critical_power` and a missing device class only take away. `haso_witness` does two things. It raises the
tier of what a key could already move alone. It ALSO puts the entity within the WITNESS reach of every client
whose `witness_scope` lists the label, wherever the entity is: `kitchen-node` in `examples/clients.yaml`
could then turn on a labelled lamp in the bedroom with one press of the kitchen button. So label only what
those clients may move with a button press. What a key can MOVE alone never grows: it is bounded by its
`key_alone` scope and the key-alone routines, and `haso-mcp reach` prints that list.

**What needs `haso_private`.** The server withholds by itself what it can tell: people, trackers, zones, alarm panels,
the sensors of the Companion app and those of Bermuda, which say where a phone is. Any other sensor that says where
people are, or what they said, looks to it like a thermometer, and is served until it wears the label. Look for them
among templates ("Everybody home") and among what other software publishes, by MQTT above all: a voice assistant that
shows its last sentence, or what it was asked to remember, on a dashboard has such entities. Label the entity, or its
device.

To forbid one entity without a label, pin it under `never` in policy.yaml (`examples/policy.yaml`).
