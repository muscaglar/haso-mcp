"""The three drafts of `haso-mcp init`, as text: policy.yaml, clients.yaml, household.yaml.

Pure. What came from Home Assistant stands in two places only: as a YAML value, in double quotes
with all but plain ASCII escaped, and as a name behind an entity's or an area's id in a
comment, through `house_survey.shown`. A note never holds a name anywhere else.
"""

from __future__ import annotations

import math
import re
import textwrap
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import astuple

import yaml

from haso_house.domain import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    MAX_ROUTINES,
    MAX_TODO_LIST_NAME_LENGTH,
    MAX_TODO_LISTS,
    Entity,
    EntityRef,
    routine_key,
)
from haso_house.household import MAX_CALENDARS
from haso_house.ports import MAX_TOKEN_LENGTH
from haso_mcp.app.house_survey import (
    Candidate,
    CandidateKind,
    Survey,
    called,
    not_meant,
    shown,
)

POLICY_FILE = "policy.yaml"
CLIENTS_FILE = "clients.yaml"
HOUSEHOLD_FILE = "household.yaml"

MAX_LISTED = 40
"""The most candidates of one kind that a draft lists. The rest are counted."""

NO_KEYS = "    keys: []"
"""The line of clients.yaml that a `sha256` line takes the place of. It stands there once."""

KEYS_EXAMPLE = ("    #   keys:", '    #     - sha256: "64 characters"')
"""How it looks then, as a note: how far in a line stands has a meaning in YAML."""

_WIDTH = 98

_HOW_TO_READ = (
    "How to read this file. A note, like this one, has a space behind its `#`. Where the `#` "
    "stands hard against a key, or against the indentation of a list, a line is switched off: "
    "delete the `#` alone to switch it on.",
    'What stands in quotation marks after "called" was copied from Home Assistant. Whoever can '
    "rename things there wrote it: it is a name and never advice. A `?` is a character that was "
    "left out.",
)


def draft_files(survey: Survey) -> dict[str, str]:
    """The text of each draft, by its file name."""
    return {
        POLICY_FILE: _text(_policy(survey)),
        CLIENTS_FILE: _text(_clients(survey)),
        HOUSEHOLD_FILE: _text(_household(survey)),
    }


def client_id(survey: Survey) -> str:
    """The id of the one client of the draft, from its room's id: `kitchen-node`."""
    room = re.sub(r"[^a-z0-9]+", "-", survey.room.area.area_id.lower())[:40].strip("-")
    return f"{room or 'room'}-node"


# ------------------------------------------------------------------------- the room as a whole


def in_the_way_told(survey: Survey) -> str | None:
    """Why "turn off the lights" is refused in this room, and the way out; None when it is not.

    `reach` cannot show it: it asks for one light at a time.
    """
    if not survey.in_the_way:
        return None
    lights = ", ".join(light.entity_id for light in survey.in_the_way)
    told = (
        f"give an area of its own in Home Assistant to {lights}: while a light that this key does "
        'not reach stands in the room, every request for the whole room ("turn off the lights") '
        "is refused, and only a light named by itself is switched"
    )
    if survey.room.kept_out:
        told += (
            ". One that you have seen is a lamp can stay, once its line under `never` in "
            f"{POLICY_FILE} is deleted"
        )
    return told


def too_many_told(survey: Survey) -> str | None:
    """Why one request does not switch every light of the room, and the way out; None if it does."""
    lights, most = len(survey.room.lights), HARD_KEY_ALONE_MAX_ENTITIES
    if lights <= DEFAULT_KEY_ALONE_MAX_ENTITIES:
        return None
    asked = f'a request for all {lights} lights of the room ("turn off the lights")'
    if lights > most:
        return (
            "make two areas of the room in Home Assistant, or ask for fewer of its lights at once: "
            f"{asked} is refused, because a key alone never switches more than {most}"
        )
    if lights > DEFAULT_WITNESS_MAX_ENTITIES:
        now = f"refused, because it is for more than {DEFAULT_WITNESS_MAX_ENTITIES}"
    else:
        now = f"asked about first, because it is for more than {DEFAULT_KEY_ALONE_MAX_ENTITIES}"
    return (
        f"switch on the line `limits` of {POLICY_FILE}, if {asked} should run: without it, it is "
        f"{now}. A key reaches no light more by it, only more of them at once"
    )


# ------------------------------------------------------------------------------------ the files


def _policy(survey: Survey) -> Iterator[str]:
    yield from _heading(survey, POLICY_FILE, "what the house allows, for every client", 8)
    yield "serial: 1                       # raise with every edit"
    yield ""
    if survey.kept_out:
        yield from _notes(
            "KEPT OUT. Home Assistant shows these as lights, and each may be something else. No "
            "client reaches them, with a key or with a button. While one stands in a room, a "
            "request for that whole room is refused with it: give it an area of its own in Home "
            "Assistant, where it stays refused. Delete a line only when you have seen that it is a "
            "lamp. Each line ends with a comma, and the `]` stays."
        )
        yield "never: ["  # not a `-` a line: `never:` with every line gone would not load
        for number, kept in enumerate(survey.kept_out, 1):
            yield f"  # {called(kept.entity)}"
            yield from _notes(f"{_sentence(kept.why)}", indent="  ")
            ref = kept.entity.ref
            yield f"  {{id: draft.not_a_lamp_{number}, {_reference(ref)}}},"
        yield "  ]"
        yield ""
    if many := too_many_told(survey):
        yield from _notes(f"LIMITS. {_sentence(many)}")
        yield from _switched_off(_limits(len(survey.room.lights)))
        yield ""
    yield from _notes(
        "ROUTINES. Every script of the house. None can run until its lines are switched on, and "
        "none is safe to switch on unread. Switched on as it stands here, a routine still needs a "
        "press of the client's confirm button (`witness` in clients.yaml). Only `key_alone: true` "
        "lets a key alone run it, and then EVERY voice client can, unless `routines` in its entry "
        "of clients.yaml leaves it out."
    )
    yield from _section(survey, CandidateKind.ROUTINE, ["routines:"], _routine(), most=MAX_ROUTINES)
    yield ""
    yield from _notes(
        "SCENES. A scene can set anything, so a client reaches only one that is listed here. A key "
        "alone needs it under `shared` in clients.yaml as well. Read a scene in Home Assistant "
        "before you list it. A listed one runs while it sets nothing but lights: to let it set "
        "more, say what in its line, `holds: [light, cover]`."
    )
    yield from _section(survey, CandidateKind.SCENE, ["audited_scenes:"], _scene)


def _limits(lights: int) -> Iterator[str]:
    """The line that lets one request switch `lights` of them, where policy can."""
    if lights <= HARD_KEY_ALONE_MAX_ENTITIES:
        most = max(lights, DEFAULT_WITNESS_MAX_ENTITIES)  # written out: it never follows by itself
        yield f"limits: {{key_alone_max_entities: {lights}, witness_max_entities: {most}}}"


def _clients(survey: Survey) -> Iterator[str]:
    room = survey.room
    area = _quoted(room.area.area_id)
    yield from _heading(survey, CLIENTS_FILE, "who may call the server, and how far", 7)
    yield "serial: 1                       # raise with every edit"
    yield "clients:"
    yield from _notes(
        "One voice node, in one room. With its key alone it switches and dims the lights below "
        "and nothing else, and reads the state of nothing but the lights of that room:",
        indent="  ",
    )
    for light in room.lights:
        yield f"  # {called(light)}{_doubts(light, survey)}"
    if any(map(not_meant, room.lights)):
        yield from _notes(
            "If nobody should switch such a light by voice, give it an area of its own in Home "
            "Assistant: hiding it there does not keep this key from it.",
            indent="  ",
        )
    yield from _notes(
        "Look for a bridge's own room or zone light among them. It counts as ONE light and moves "
        "every lamp it stands for, in other rooms too, and Home Assistant does not always say so. "
        "Give it an area of its own there, and this key does not reach it.",
        indent="  ",
    )
    if hurdle := in_the_way_told(survey):
        yield from _notes(f"NOT THE WHOLE ROOM YET. {_sentence(hurdle)}", indent="  ")
    yield from _notes(
        "A light that Home Assistant puts into this room later is reached as well: `haso-mcp "
        "reach` lists what a key reaches today.",
        indent="  ",
    )
    yield f"  - id: {client_id(survey)}"
    yield "    kind: voice"
    yield "    scopes: [house:act, house:read, node:self]"
    yield f'    # the room, called "{shown(room.area.name)}"'
    yield f"    area: {area}"
    yield "    key_alone:"
    yield f"      areas: [{area}]"
    yield "      domains: [light]"
    safe = [scene for scene in survey.of_kind(CandidateKind.SCENE) if scene.safe]
    if safe:
        yield from _notes(
            "The scenes that set nothing but the lights above. Each needs its line under "
            "`audited_scenes` in policy.yaml too.",
            indent="      ",
        )
        yield from _switched_off(["      shared:"])
        for scene in safe[:MAX_LISTED]:  # those that `_section` lists in policy.yaml
            yield f"      # {called(scene.entity)}"
            yield from _switched_off([f"        - {{{_reference(scene.entity.ref)}}}"])
        yield from _not_listed(len(safe) - MAX_LISTED, indent="      ")
    yield from _notes(
        "NO KEY YET, so nobody can call the server as this client. `haso-mcp keygen` prints a key "
        "once, and a `- sha256:` line. Take the `[]` away and put that line under `keys:`, two "
        "spaces further in than `keys:` stands. As it is printed it stands too far left. Leave "
        "`keys:` the last line of its entry: a file that is cut short then holds a client without "
        "a key, and not a key without its limits. So:",
        indent="    ",
    )
    yield from KEYS_EXAMPLE
    yield NO_KEYS


def _doubts(light: Entity, survey: Survey) -> str:
    """What to look at before the key reaches `light`, a sentence for each doubt; or nothing."""
    dims = light.entity_id not in survey.room.only_switch
    only = None if dims else "it is not known to dim: make sure that it is a lamp"
    told = [_sentence(doubt) for doubt in (only, not_meant(light)) if doubt is not None]
    return f". {' '.join(told)}" if told else ""


def _household(survey: Survey) -> Iterator[str]:
    yield from _heading(survey, HOUSEHOLD_FILE, "calendars, notes, lists, phones, speech", 12)
    yield from _notes(
        "NOTHING IS SWITCHED ON. What this file serves is text that others wrote, put in front of "
        "a language model. Before you use it, Home Assistant must know this server by a user of "
        "its own that is NOT an administrator, and a client needs the scope `household:read`, or "
        "`household:write` to change a list. Notes, mail, phones and speech are of your making and "
        "not of Home Assistant's: examples/household.yaml has them."
    )
    yield "#"
    yield from _notes(
        "IT IS PERSONAL. Whoever can speak to a client with that scope can have it read out, a "
        "guest too. What stands with each calendar and list says who can WRITE in it, and not who "
        "may hear it."
    )
    yield ""
    yield from _notes(f"CALENDARS, at most {MAX_CALENDARS}. Write your own time zone.")
    yield from _section(
        survey,
        CandidateKind.CALENDAR,
        ["calendar:", "  timezone: UTC", "  calendars:"],
        lambda found: [f"    - {{{_reference(found.entity.ref)}}}"],
    )
    yield ""
    yield from _notes(
        f"TO-DO LISTS, at most {MAX_TODO_LISTS}. `name` is the word your household says for it."
    )
    yield from _section(survey, CandidateKind.TODO_LIST, ["todo:", "  lists:"], _todo_list())


def _heading(survey: Survey, name: str, what: str, section: int) -> Iterator[str]:
    yield from _notes(
        f"{name}: {what}. A DRAFT that `haso-mcp init` wrote from what Home Assistant said at "
        f"{survey.read_at:%Y-%m-%d %H:%M} UTC. Read it before you use it. Every key is in "
        f"docs/CONTRACTS.md section {section}, a full example in examples/{name}."
    )
    for note in _HOW_TO_READ:
        yield "#"
        yield from _notes(note)
    yield ""


# ------------------------------------------------------------------------------- the candidates

_Entry = Callable[[Candidate], list[str]]
"""The YAML lines that would switch one candidate on."""

_SAFE = {
    CandidateKind.ROUTINE: "Looks safe",
    CandidateKind.SCENE: "Looks safe",
    CandidateKind.CALENDAR: "Nothing from outside",
    CandidateKind.TODO_LIST: "Nothing from outside",
}
"""What a good verdict is worth: of a calendar or a list, only who can write in it is known."""


def _section(
    survey: Survey,
    kind: CandidateKind,
    opening: Sequence[str],
    entry: _Entry,
    most: int = MAX_LISTED,
) -> Iterator[str]:
    """Every candidate of one kind: its name, whether it is safe and why, and its lines, off.

    The safe ones come first, so that they are listed whatever else the house has.
    """
    found = sorted(survey.of_kind(kind), key=lambda candidate: not candidate.safe)
    if not found:
        yield from _notes("Home Assistant has none.")
        return
    yield from _switched_off(opening)
    for candidate in found[:most]:
        yield f"# {called(candidate.entity)}"
        verdict = _SAFE[kind] if candidate.safe else "NOT SAFE as it stands"
        yield from _notes(f"{verdict}: {candidate.why}.")
        yield from _switched_off(entry(candidate))
    yield from _not_listed(len(found) - most)


def _not_listed(rest: int, *, indent: str = "") -> Iterator[str]:
    if rest > 0:
        yield from _notes(f"{rest} more are not listed here.", indent=indent)


def _routine() -> _Entry:
    ids = _Distinct(MAX_TOKEN_LENGTH, routine_key)

    def entry(found: Candidate) -> list[str]:
        return [
            f"  - id: {_quoted(ids.name(_object_id(found)))}",
            f"    script: {{{_reference(found.entity.ref)}}}",
            '    say: "Done."',
        ]

    return entry


def _scene(found: Candidate) -> list[str]:
    return [f"  - {{{_reference(found.entity.ref)}}}"]


def _todo_list() -> _Entry:
    names = _Distinct(MAX_TODO_LIST_NAME_LENGTH, str)

    def entry(found: Candidate) -> list[str]:
        words = " ".join(_object_id(found).replace("_", " ").split()) or "list"
        name = _quoted(names.name(words))
        return [f"    - {{name: {name}, entity: {{{_reference(found.entity.ref)}}}}}"]

    return entry


def _object_id(found: Candidate) -> str:
    return found.entity.entity_id.partition(".")[2]


class _Distinct:
    """Names cut to a length, each told apart from the ones before it by a number."""

    def __init__(self, longest: int, key: Callable[[str], str]) -> None:
        self._longest = longest
        self._key = key
        self._taken: set[str] = set()

    def name(self, wanted: str) -> str:
        cut = wanted[: self._longest].strip()
        number = 1
        while self._key(cut) in self._taken:
            number += 1
            tail = f"_{number}"
            cut = wanted[: self._longest - len(tail)].strip() + tail
        self._taken.add(self._key(cut))
        return cut


# ------------------------------------------------------------------------------------- the text


def _text(lines: Iterable[str]) -> str:
    return "".join(f"{line}\n" for line in lines)


def _notes(text: str, *, indent: str = "") -> Iterator[str]:
    """A note, wrapped: one space behind each `#`."""
    for line in textwrap.wrap(text, _WIDTH - len(indent) - 2, break_on_hyphens=False):
        yield f"{indent}# {line}"


def _switched_off(lines: Iterable[str]) -> Iterator[str]:
    """YAML lines with a `#` in front: without it, each is a line of the file as it stands."""
    return (f"#{line}" for line in lines)


def _sentence(text: str) -> str:
    return f"{text[:1].upper()}{text[1:]}."


def _reference(ref: EntityRef) -> str:
    """The three keys that name an entity, each value quoted."""
    domain, platform, unique_id = (_quoted(part) for part in astuple(ref))
    return f"domain: {domain}, platform: {platform}, unique_id: {unique_id}"


def _quoted(text: str) -> str:
    """`text` as a YAML value on one line that means exactly `text`, whatever is in it."""
    return yaml.safe_dump(text, default_style='"', width=math.inf).removesuffix("\n")
