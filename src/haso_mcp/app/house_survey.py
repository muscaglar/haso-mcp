"""What `haso-mcp init` makes of a house it has read: one room, and what could be switched on next.

Pure, over one snapshot. Whoever can rename a thing in Home Assistant wrote its name, so a name
never speaks in anything's favour here: one that speaks of a door can keep a light out of the
draft, and no name lets one in or makes a script safe. `shown` is the only way a name leaves.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain import (
    GROUP_PLATFORM,
    WITNESS_LABEL,
    Area,
    AreaId,
    Entity,
    EntityId,
    HasoError,
    HouseSnapshot,
    LookPart,
    NeverRules,
    folded,
    parts_taken,
)

MAX_ROOMS_TOLD = 40
"""The most rooms a message names."""

MAX_SHOWN = 40
"""The most characters of a name that are shown."""

_SHOWN_MARKS = frozenset(" -_'&+/")
_LEFT_TO_RIGHT = frozenset({"L", "EN"})
_WRITTEN_IN_WORDS = frozenset("\u3005\u30fc\uff70\u0e46")
"""The modifier letters of ordinary Japanese and Thai words. Others can pass for a quotation mark,
an apostrophe, a colon or a full stop."""
_NO_LETTER_TO_THE_EYE = frozenset("\ua78b\ua78c\u115f\u1160\u3164\uffa0")
"""Letters to Unicode: two apostrophes, and four blanks."""
_IDENTIFIER = re.compile(r"[a-z0-9_]{1,40}")
_WORD = re.compile(r"[a-z0-9]+")

_WAY_IN = frozenset(
    {"alarm", "barrier", "bell", "buzzer", "door", "doorbell", "doors", "garage", "gate", "gates"}
    | {"intercom", "latch", "lock", "locks", "opener", "release", "roller", "shutter", "shutters"}
    | {"siren", "strike", "unlock"}
    | {"backdoor", "doorlock", "frontdoor", "garagedoor", "maglock"}  # as an id often has it
)
_APPLIANCE = frozenset(
    {"boiler", "charger", "cooker", "freezer", "fridge", "heater", "heating", "hob", "kettle"}
    | {"oven", "pump", "router", "server", "valve"}
)
_DRASTIC = frozenset(
    {"arm", "delete", "disarm", "open", "reboot", "reset", "restart", "shutdown", "wipe"}
)
"""English words only, which the drafts say."""

_GUARDS = frozenset({"alarm_control_panel", "camera", "lock", "siren", "valve"})
"""Beside one of these on ONE device, a light that only switches may be a door release."""

_KEPT_IN_HOME_ASSISTANT = frozenset({"local_calendar", "local_todo", "shopping_list"})
"""The platforms of calendars and lists that nobody but a user of Home Assistant writes in."""

_NEVER = NeverRules.with_additions()


class SurveyError(HasoError):
    """There is no one room to draft for. The message names rooms, by id and as `shown`."""


class CandidateKind(StrEnum):
    """What a candidate could become, and so which file it stands in as a comment."""

    ROUTINE = "routine"
    SCENE = "scene"
    CALENDAR = "calendar"
    TODO_LIST = "todo_list"


_DOMAINS = {
    CandidateKind.ROUTINE: "script",
    CandidateKind.SCENE: "scene",
    CandidateKind.CALENDAR: "calendar",
    CandidateKind.TODO_LIST: "todo",
}


@dataclass(frozen=True, slots=True)
class Candidate:
    """Something the owner may switch on after reading it: whether it looks safe, and why."""

    kind: CandidateKind
    entity: Entity
    safe: bool
    why: str


@dataclass(frozen=True, slots=True)
class KeptOut:
    """A `light` of any room that may be no lamp. The draft refuses it to every client."""

    entity: Entity
    why: str


@dataclass(frozen=True, slots=True)
class Room:
    """One room: the lights a key alone would reach there, and those kept out of its reach.

    `only_switch` are the lights that do not dim, or do not say so: each may be a plug or a relay.
    """

    area: Area
    lights: tuple[Entity, ...]
    kept_out: tuple[KeptOut, ...] = ()
    only_switch: frozenset[EntityId] = frozenset()


@dataclass(frozen=True, slots=True)
class Survey:
    """What the drafts are written from: the room, every room with lights, and the candidates.

    `kept_out` is of the whole house, as policy.yaml is: a room that the owner gives the key later
    brings no door release with it.
    """

    read_at: datetime
    room: Room
    rooms: tuple[Room, ...]
    kept_out: tuple[KeptOut, ...]
    candidates: tuple[Candidate, ...]

    @classmethod
    def of(cls, snapshot: HouseSnapshot, asked: str | None = None) -> Survey:
        """Survey the house for the room `asked` for: an area's name, alias or id.

        With none asked for it is the room with the most lights, the first by id of equals.

        Raises:
            SurveyError: No such room, more than one, or no light to reach in it.
        """
        rooms = [_room(area, snapshot) for area in snapshot.areas.values()]
        lit = [room for room in rooms if room.lights]
        lit.sort(key=lambda room: (-len(room.lights), room.area.area_id))
        room = _chosen(snapshot, lit, asked)
        entities = [snapshot.entities[entity_id] for entity_id in sorted(snapshot.entities)]
        candidates = tuple(
            _judged(kind, entity, room, snapshot)
            for kind in CandidateKind
            for entity in entities
            if entity.domain == _DOMAINS[kind]
        )
        kept_out = [kept for each in rooms for kept in each.kept_out]
        kept_out.sort(key=lambda kept: kept.entity.entity_id)
        return cls(snapshot.synced_at, room, tuple(lit), tuple(kept_out), candidates)

    def of_kind(self, kind: CandidateKind) -> tuple[Candidate, ...]:
        """The candidates of one kind, by entity id."""
        return tuple(candidate for candidate in self.candidates if candidate.kind is kind)


def shown(text: str) -> str:
    """`text` from Home Assistant as it may stand in a comment or on a terminal: one short line.

    Letters and digits written from left to right stay, with spaces and a few marks. Anything
    else is a `?`: what would end the line or the quotation, or look as if it did, move the cursor,
    turn the text around (direction marks, and letters written from right to left) or punctuate a
    sentence.
    """
    line = " ".join(unicodedata.normalize("NFC", text).split()).replace("''", "??")
    kept = "".join(char if _may_be_shown(char) else "?" for char in line)
    return kept if len(kept) <= MAX_SHOWN else f"{kept[: MAX_SHOWN - 3]}..."


def called(entity: Entity) -> str:
    """An entity by its id and its name, as a comment may say it."""
    return f'{entity.entity_id}, called "{shown(entity.name)}"'


def _may_be_shown(char: str) -> bool:
    if char in _SHOWN_MARKS or char in _WRITTEN_IN_WORDS:
        return True
    a_mark = unicodedata.category(char) == "Lm" or char in _NO_LETTER_TO_THE_EYE
    return char.isalnum() and not a_mark and unicodedata.bidirectional(char) in _LEFT_TO_RIGHT


# ------------------------------------------------------------------------------------ the room


def _chosen(snapshot: HouseSnapshot, lit: Sequence[Room], asked: str | None) -> Room:
    """The room asked for, or the first of `lit`."""
    if not lit:
        raise SurveyError(
            "no room of this house has a light a key alone could switch: give a light an area in "
            "Home Assistant first"
        )
    if asked is None:
        return lit[0]
    called = snapshot.areas_called(asked)
    if asked in called:  # two rooms of one name, and this is the id of one of them
        called = frozenset({AreaId(asked)})
    found = [room for room in lit if room.area.area_id in called]
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        problem = "more than one room goes by that name: give the id of one"
    elif called:
        problem = "that room has no light a key alone could switch"
    else:
        problem = "no room of this house goes by that name"
    raise SurveyError(f"{problem}. Rooms with lights: {rooms_told(lit)}")


def rooms_told(rooms: Sequence[Room]) -> str:
    """Rooms by id, name and number of lights, for a person to choose one from."""
    told = [
        f'{shown(room.area.area_id)} (called "{shown(room.area.name)}", {len(room.lights)})'
        for room in rooms[:MAX_ROOMS_TOLD]
    ]
    return ", ".join(told)


def _room(area: Area, snapshot: HouseSnapshot) -> Room:
    """The lights of `area` that a key alone would reach, by the rules the engine will apply.

    A group light is no light of its own: policy judges its members, each in its own room.
    """
    found = [
        entity
        for entity in snapshot.entities_in(area.area_id)
        if entity.domain == "light"
        and entity.ref.platform != GROUP_PLATFORM
        and WITNESS_LABEL not in entity.labels
        and _NEVER.match(entity) is None
    ]
    doubts = {light.entity_id: _doubt_about(light, area, snapshot) for light in found}
    single = {
        light.entity_id
        for light in found
        if doubts[light.entity_id] is None and not _members(light, snapshot)
    }
    for light in found:  # one that stands for others is no better than the worst of them
        if any(member not in single for member in _members(light, snapshot)):
            doubts[light.entity_id] = "it stands for something else than the lamps of its room"
    lights = tuple(light for light in found if doubts[light.entity_id] is None)
    kept_out = tuple(
        KeptOut(light, doubt) for light in found if (doubt := doubts[light.entity_id]) is not None
    )
    switches = (light.entity_id for light in lights if _may_only_switch(light, snapshot))
    return Room(area, lights, kept_out, frozenset(switches))


def _doubt_about(light: Entity, area: Area, snapshot: HouseSnapshot) -> str | None:
    """Why a `light` may be something else than a lamp; None when nothing says so."""
    if not _may_only_switch(light, snapshot):  # no door release and no boiler can be dimmed
        return None
    words = _words_of(light) - _words(area.name, *area.aliases, area.area_id)
    if words & _WAY_IN:
        return "it is not known to dim, and its name speaks of a door, a lock or an alarm"
    if words & _APPLIANCE:
        return "it is not known to dim, and its name speaks of an appliance"
    if light.device_id is not None and any(
        other.device_id == light.device_id and _guards(other)
        for other in snapshot.entities.values()
    ):
        return "it is not known to dim, and its device is also a lock, a camera, an alarm or a gate"
    return None


def _members(entity: Entity, snapshot: HouseSnapshot) -> tuple[str, ...]:
    """What Home Assistant says an entity stands for; nothing when it says nothing.

    What is no text in that list is kept as an id that no entity has, never left out.
    """
    state = snapshot.state(entity.entity_id)
    listed = None if state is None else state.attributes.get("entity_id")
    if not isinstance(listed, Sequence) or isinstance(listed, str):
        return ()
    return tuple(member if isinstance(member, str) else "" for member in listed)


def _may_only_switch(light: Entity, snapshot: HouseSnapshot) -> bool:
    """Whether a light says that it only switches, or does not say how it is lit."""
    state = snapshot.state(light.entity_id)
    modes = None if state is None else state.attributes.get("supported_color_modes")
    unsaid = not isinstance(modes, Sequence) or isinstance(modes, str) or not modes
    return unsaid or LookPart.BRIGHTNESS not in parts_taken(modes)


def _guards(entity: Entity) -> bool:
    entry = entity.domain == "cover" and _NEVER.match(entity) is not None
    return entry or entity.domain in _GUARDS


def _words(*texts: str) -> frozenset[str]:
    return frozenset(word for text in texts for word in _WORD.findall(folded(text)))


def _words_of(entity: Entity) -> frozenset[str]:
    object_id = entity.entity_id.partition(".")[2].replace("_", " ")
    return _words(entity.name, *entity.aliases, object_id)


# ------------------------------------------------------------------------------ the candidates


def _judged(kind: CandidateKind, entity: Entity, room: Room, snapshot: HouseSnapshot) -> Candidate:
    """Whether the owner could switch `entity` on, and why. In doubt it is not safe."""
    if kind in (CandidateKind.CALENDAR, CandidateKind.TODO_LIST):
        safe, why = _who_writes(entity)
    elif _NEVER.match(entity) is not None:
        safe, why = False, "it is labelled critical_power, so every client is refused it anyway"
    elif kind is CandidateKind.SCENE:
        safe, why = _what_a_scene_sets(entity, room, snapshot)
    else:
        safe, why = False, _why_no_script_is_safe(entity)
    return Candidate(kind, entity, safe, why)


def _why_no_script_is_safe(script: Entity) -> str:
    if _words_of(script) & (_WAY_IN | _APPLIANCE | _DRASTIC):
        return (
            "a script can do anything, and the name of this one speaks of a door, a lock, an "
            "alarm, an appliance or a restart"
        )
    return "a script can do anything, and this server cannot see what: read it first"


def _what_a_scene_sets(scene: Entity, room: Room, snapshot: HouseSnapshot) -> tuple[bool, str]:
    """A scene of Home Assistant itself says what it sets. One of an integration need not."""
    told = _members(scene, snapshot) if scene.ref.platform == "homeassistant" else ()
    if not told:
        return False, "Home Assistant does not say what it sets: look there first"
    lights = {light.entity_id for light in room.lights}
    others = [member for member in told if member not in lights]
    if not others:
        return True, "Home Assistant says that it sets only the lights this key reaches"
    first = next((other for other in others if EntityId(other) in snapshot.entities), None)
    what = "something this server does not know" if first is None else first
    more = f" and {len(others) - 1} more" if len(others) > 1 else ""
    return False, f"it also sets {what}{more}, which this key does not reach"


def _who_writes(source: Entity) -> tuple[bool, str]:
    """A calendar or a list is text for a language model: what matters is who can write it."""
    platform = source.ref.platform
    if platform in _KEPT_IN_HOME_ASSISTANT:
        return True, "it is kept in Home Assistant, so only the users of that write in it"
    kept_by = platform if _IDENTIFIER.fullmatch(platform) else "an integration"
    return False, (
        f"{kept_by} brings it in from outside, so whoever shares it or can send an invitation "
        "puts words in front of the language model"
    )
