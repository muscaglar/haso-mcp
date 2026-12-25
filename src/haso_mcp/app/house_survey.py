"""What `haso-mcp init` makes of a house it has read: one room, and what could be switched on next.

Pure, over one snapshot. Whoever can rename a thing in Home Assistant wrote its name, so a name
never speaks in anything's favour here: one that speaks of a door can keep a light out of the
draft, and no name, a room's included, lets one in or makes a script safe. `shown` is the only way
a name leaves.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain import (
    GROUP_PLATFORM,
    WITNESS_LABEL,
    Area,
    Entity,
    EntityId,
    HasoError,
    HouseSnapshot,
    LookPart,
    NeverRules,
    folded,
    parts_taken,
    singular_key,
)
from haso_house.policy import group_verdict, switched_behind, verdict_behind

MAX_ROOMS_TOLD = 40
"""The most rooms a message names."""

MAX_SHOWN = 40
"""The most characters of a name that are shown."""

_SHOWN = frozenset("0123456789 -_'&+/\u3005\u30fc\u0e46")
"""Digits, the few marks a name needs, and three signs of ordinary Japanese and Thai words."""
_TWO_CASES = ("LATIN ", "GREEK ", "CYRILLIC ", "ARMENIAN ", "GEORGIAN ")
_ONE_CASE = (
    *("CJK UNIFIED IDEOGRAPH-", "HIRAGANA LETTER ", "KATAKANA LETTER ", "HANGUL SYLLABLE "),
    *("THAI CHARACTER ", "DEVANAGARI LETTER ", "BENGALI LETTER ", "TAMIL LETTER "),
)
"""How Unicode begins the names of the letters that are shown. A list of what to leave out would
never be complete: other scripts have letters that pass for a quotation mark, a colon or a stop."""
_SALTILLO = frozenset("\ua78b\ua78c")
"""Latin letters in two cases to Unicode, and apostrophes to the eye."""
_IDENTIFIER = re.compile(r"[a-z0-9_]{1,40}")
_WORD = re.compile(r"[a-z]+")
_HUMP = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
"""The words of `GateLock` and `mainGATE`, before the case that tells them apart is folded away."""

_WAY_IN = frozenset(
    {"alarm", "barrier", "bell", "buzzer", "deadbolt", "door", "garage", "gate", "intercom"}
    | {"latch", "lock", "opener", "release", "roller", "shutter", "siren", "strike", "unlock"}
)
_APPLIANCE = frozenset(
    {"boiler", "charger", "cooker", "freezer", "fridge", "heater", "heating", "hob", "kettle"}
    | {"oven", "pump", "router", "server", "valve"}
)
_DRASTIC = frozenset(
    {"arm", "delete", "disarm", "open", "reboot", "reset", "restart", "shutdown", "wipe"}
)
"""English words only, which the drafts say, and in the singular."""
_JOINED = frozenset(
    {"back", "car", "dead", "fire", "front", "garden", "heat", "house", "mag", "main", "pad"}
    | {"patio", "pool", "rear", "side", "smoke", "water"}
)
"""What stands before such a word in ONE word, as an id often has it: `frontdoor`, `maglock`."""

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
    """A `light`, in a room or in none, that may be no lamp: the draft refuses it to everybody."""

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

    `kept_out` is of the whole house, as policy.yaml is, with what stands in no room: neither a room
    that the owner gives the key later nor a light that is given a room brings a door release.
    `in_the_way` are the other lights that stand in the room: policy decides on a request for the
    room as a whole, so each of them has "turn off the lights" refused.
    """

    read_at: datetime
    room: Room
    rooms: tuple[Room, ...]
    kept_out: tuple[KeptOut, ...]
    candidates: tuple[Candidate, ...]
    in_the_way: tuple[Entity, ...] = ()

    @classmethod
    def of(cls, snapshot: HouseSnapshot, asked: str | None = None) -> Survey:
        """Survey the house for the room `asked` for: an area's name, alias or id.

        With none asked for it is the room with the most lights that people mean (`not_meant`),
        the first by id of equals.

        Raises:
            SurveyError: No such room, more than one, or no light to reach in it.
        """
        rooms = [_room(area, snapshot) for area in snapshot.areas.values()]
        rooms.sort(key=lambda room: (-_meant(room), room.area.area_id))
        room = _chosen(snapshot, rooms, asked)
        entities = [snapshot.entities[entity_id] for entity_id in sorted(snapshot.entities)]
        candidates = tuple(
            _judged(kind, entity, room, snapshot)
            for kind in CandidateKind
            for entity in entities
            if entity.domain == _DOMAINS[kind]
        )
        kept_out = [kept for each in rooms for kept in each.kept_out]
        kept_out += _kept_out_of_no_room(snapshot)
        kept_out.sort(key=lambda kept: kept.entity.entity_id)
        lit = tuple(room for room in rooms if room.lights)
        in_the_way = _in_the_way(room, snapshot)
        return cls(snapshot.synced_at, room, lit, tuple(kept_out), candidates, in_the_way)

    def of_kind(self, kind: CandidateKind) -> tuple[Candidate, ...]:
        """The candidates of one kind, by entity id."""
        return tuple(candidate for candidate in self.candidates if candidate.kind is kind)


def shown(text: str) -> str:
    """`text` from Home Assistant as it may stand in a comment or on a terminal: one short line.

    The letters of the scripts names are written in stay (from left to right all of them), with
    digits, spaces and a few marks. Anything else is a `?`: what would end the line or the
    quotation, or look as if it did, move the cursor, turn the text around or punctuate a sentence.
    """
    line = " ".join(unicodedata.normalize("NFKC", text).split()).replace("''", "??")
    kept = "".join(char if char in _SHOWN or _is_a_plain_letter(char) else "?" for char in line)
    return kept if len(kept) <= MAX_SHOWN else f"{kept[: MAX_SHOWN - 3]}..."


def called(entity: Entity) -> str:
    """An entity by its id and its name, as a comment may say it."""
    return f'{entity.entity_id}, called "{shown(entity.name)}"'


def not_meant(light: Entity) -> str | None:
    """Why nobody may mean `light` by "the lights", as Home Assistant has it; None when they may.

    The key reaches it all the same: hiding an entity changes no permission, and nor does what
    kind of entity its device says it is.
    """
    if light.hidden:
        return "you have hidden it in Home Assistant"
    if light.entity_category is not None:
        return "its device calls it a setting or a diagnostic, so it may be a status light"
    return None


def _meant(room: Room) -> int:
    return sum(not_meant(light) is None for light in room.lights)


def _is_a_plain_letter(char: str) -> bool:
    scripts = {"Lu": _TWO_CASES, "Ll": _TWO_CASES, "Lo": _ONE_CASE}.get(unicodedata.category(char))
    return (
        scripts is not None and unicodedata.name(char).startswith(scripts) and char not in _SALTILLO
    )


# ------------------------------------------------------------------------------------ the room


def _chosen(snapshot: HouseSnapshot, rooms: Sequence[Room], asked: str | None) -> Room:
    """The room asked for, or the first of `rooms` that has a light."""
    lit = [room for room in rooms if room.lights]
    if not lit:
        raise SurveyError(
            "no room of this house has a light a key alone could switch"
            f"{_kept_out_told(kept for room in rooms for kept in room.kept_out)}: give a light an "
            "area in Home Assistant first"
        )
    if asked is None:
        return lit[0]
    ids = {asked} if asked in snapshot.areas else snapshot.areas_called(asked)
    found = [room for room in rooms if room.area.area_id in ids]
    if len(found) == 1 and found[0].lights:
        return found[0]
    if len(found) > 1:  # also when only one of them has lights: the other may be the one meant
        raise SurveyError(
            f"more than one room goes by that name, so give the id of one: {rooms_told(found)}"
        )
    if found:
        kept_out = _kept_out_told(found[0].kept_out)
        problem = f"{rooms_told(found)} has no light a key alone could switch{kept_out}"
    else:
        problem = f'no room of this house goes by the name "{shown(asked)}"'
    raise SurveyError(f"{problem}. Rooms with lights: {rooms_told(lit)}")


def rooms_told(rooms: Sequence[Room]) -> str:
    """Rooms by id, name and number of lights, for a person to choose one from."""
    told = [
        f'{shown(room.area.area_id)} (called "{shown(room.area.name)}", {len(room.lights)})'
        for room in rooms[:MAX_ROOMS_TOLD]
    ]
    return ", ".join(told)


def _kept_out_told(kept_out: Iterable[KeptOut]) -> str:
    """The lights that are missing for a reason, so that nobody looks for them in vain."""
    lights = [kept.entity.entity_id for kept in kept_out][:MAX_ROOMS_TOLD]
    told = f" (by its name or its device this may be no lamp: {', '.join(lights)})"
    return told if lights else ""


def _room(area: Area, snapshot: HouseSnapshot) -> Room:
    """The lights of `area` that a key alone would reach, by the rules the engine will apply."""
    here = snapshot.entities_in(area.area_id)
    found = [entity for entity in here if _is_one_light(entity, snapshot)]
    doubts = _doubts_about(found, snapshot)
    lights = tuple(light for light in found if light.entity_id not in doubts)
    switches = (light.entity_id for light in lights if _may_only_switch(light, snapshot))
    return Room(area, lights, _kept_out(found, doubts), frozenset(switches))


def _in_the_way(room: Room, snapshot: HouseSnapshot) -> tuple[Entity, ...]:
    """The lights that stand in `room` and that the key does not reach, for whatever reason.

    A group of nothing but lights it does reach is none of them: policy takes a group apart, and
    holds it to a label of its own.
    """
    reached = {light.entity_id for light in room.lights}
    groups = {
        entity.entity_id: _members(entity, snapshot)
        for entity in snapshot.entities.values()
        if entity.ref.platform == GROUP_PLATFORM and group_verdict(_NEVER, entity) is None
    }
    for _ in groups:  # a group of groups is reached a round after those in it
        reached |= {group for group, held in groups.items() if held and reached.issuperset(held)}
    return tuple(
        entity
        for entity in snapshot.entities_in(room.area.area_id)
        if entity.domain == "light" and entity.entity_id not in reached
    )


def _kept_out_of_no_room(snapshot: HouseSnapshot) -> Iterable[KeptOut]:
    """The same of the lights that stand in no room as yet, each judged alone."""
    for light in snapshot.entities.values():
        if light.area_id not in snapshot.areas and _is_one_light(light, snapshot):
            yield from _kept_out([light], _doubts_about([light], snapshot))


def _kept_out(found: Iterable[Entity], doubts: Mapping[EntityId, str]) -> tuple[KeptOut, ...]:
    return tuple(KeptOut(one, doubts[one.entity_id]) for one in found if one.entity_id in doubts)


def _is_one_light(entity: Entity, snapshot: HouseSnapshot) -> bool:
    """Whether policy would judge `entity` as one light, and let a key alone act on it.

    A group light is no light of its own: policy judges its members, each in its own room. One that
    SHOWS a group of switches is judged by each of those as well.
    """
    if entity.domain != "light" or entity.ref.platform == GROUP_PLATFORM:
        return False
    behind = switched_behind(snapshot, [entity])
    return (
        WITNESS_LABEL not in entity.labels
        and _NEVER.match(entity) is None
        and behind is not None
        and not any(verdict_behind(_NEVER, one) for one in (*behind.groups, *behind.members))
    )


def _doubts_about(found: Sequence[Entity], snapshot: HouseSnapshot) -> dict[EntityId, str]:
    """Which lights of one room may be something else than a lamp of it, and why."""
    doubts = {one.entity_id: why for one in found if (why := _doubt_about(one, snapshot))}
    single = {
        light.entity_id
        for light in found
        if light.entity_id not in doubts and not _members(light, snapshot)
    }
    for light in found:  # one that stands for others is no better than the worst of them
        if any(member not in single for member in _members(light, snapshot)):
            doubts[light.entity_id] = "it stands for something else than the lamps of its room"
    return doubts


def _doubt_about(light: Entity, snapshot: HouseSnapshot) -> str | None:
    """Why a `light` may be something else than a lamp; None when nothing says so.

    That its ROOM is called a garage or a gate excuses no word: a room's name is a name too.
    """
    if not _may_only_switch(light, snapshot):  # no door release and no boiler can be dimmed
        return None
    switched = tuple(_switched_by(light, snapshot))
    words = frozenset(word for one in switched for word in _words_of(one))
    if _speaks_of(words, _WAY_IN):
        return "it is not known to dim, and its name speaks of a door, a lock or an alarm"
    if _speaks_of(words, _APPLIANCE):
        return "it is not known to dim, and its name speaks of an appliance"
    guards = [one for one in snapshot.entities.values() if _guards(one)]
    if any(one.shares_device_with(guard) for one in switched for guard in guards):
        return "it is not known to dim, and its device is also a lock, a camera, an alarm or a gate"
    return None


def _switched_by(light: Entity, snapshot: HouseSnapshot) -> Iterable[Entity]:
    """A light, the switch it shows and, when that is a group, all in it: each of them can warn."""
    yield light
    if light.shows is not None:
        yield light.shows
    behind = switched_behind(snapshot, [light])
    if behind is not None:
        yield from (*behind.groups, *behind.members)


def _members(entity: Entity, snapshot: HouseSnapshot) -> tuple[str, ...]:
    """What Home Assistant says an entity stands for; nothing when it says nothing."""
    return snapshot.members_of(entity.entity_id) or ()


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
    """The words of `texts`, singular and without digits: "Gate2" is a gate, "FrontDoors" a door."""
    found = [
        word for text in texts for word in (*_WORD.findall(folded(text)), *_HUMP.findall(text))
    ]
    return frozenset(singular_key(word.lower()) for word in found)


def _words_of(entity: Entity) -> frozenset[str]:
    return _words(entity.name, *entity.aliases, entity.entity_id.partition(".")[2])


def _speaks_of(words: Iterable[str], subject: frozenset[str]) -> bool:
    """Whether one of `words` is of `subject`, alone or behind another word: `dooropener`."""
    return any(word.removeprefix(first) in subject for word in words for first in subject | _JOINED)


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
    if _speaks_of(_words_of(script), _WAY_IN | _APPLIANCE | _DRASTIC):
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
    known = [found for other in others if (found := snapshot.entity(EntityId(other))) is not None]
    known.sort(key=lambda found: (not _guards(found), found.domain == "light"))
    what = known[0].entity_id if known else "something this server does not know"  # worst first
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
