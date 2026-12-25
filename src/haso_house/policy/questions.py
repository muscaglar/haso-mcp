"""The question of a client that is asked first (`Client.confirm`): the action, thing and room.

"Shall I turn off the lights in the Lounge?" is told from "... in the Study?" by ear, which a
bare "Shall I go ahead?" is not. The one place where policy speaks a name, so it is bounded:

- every target is inside the client's reach by the time a question is worded, and what is counted
  as "the lights in the Lounge" is what that client may READ: a light it cannot see is never the
  reason for other words;
- a name that cannot be said, or that is only an entity id, gives way to the kind of thing;
- a number is the one that would be SENT, after the owner's clamps, never the one asked for;
- an agent scene's name stays unsaid, as in the press prompt: its lights are what is approved.

Pure: no I/O, no clock, no telemetry. The words are English, as every sentence of the server is.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType

from haso_house.domain import (
    COLOR_NAMES,
    GROUP_PLATFORM,
    ActionKind,
    AreaId,
    Entity,
    HouseSnapshot,
    JsonValue,
    ProposedWork,
    RoutineRun,
    SceneRun,
    ServiceCall,
    is_routine_phrase,
    rgb_of,
)

_K = ActionKind

_WORDS: Mapping[ActionKind, str] = MappingProxyType(
    {
        _K.TURN_ON: "turn on {what}",
        _K.TURN_OFF: "turn off {what}",
        _K.SET_BRIGHTNESS: "set {what} to {value}",
        _K.SET_LIGHT: "set {what} to {value}",
        _K.SET_TEMPERATURE: "set {what} to {value}",
        _K.SET_HVAC_MODE: "set {what} to {value}",
        _K.SET_VOLUME: "set the volume of {what} to {value}",
        _K.MUTE: "mute {what}",
        _K.UNMUTE: "unmute {what}",
        _K.MEDIA_PLAY: "resume {what}",
        _K.MEDIA_PAUSE: "pause {what}",
        _K.MEDIA_STOP: "stop {what}",
        _K.MEDIA_NEXT: "skip to the next track on {what}",
        _K.MEDIA_PREVIOUS: "go back a track on {what}",
        _K.OPEN: "open {what}",
        _K.CLOSE: "close {what}",
        _K.STOP: "stop {what}",
        _K.SET_POSITION: "set {what} to {value} open",
        _K.START: "start {what}",
        _K.RETURN_TO_BASE: "send {what} back to base",
    }
)
"""How each action is said. One that takes a number or a word has a `{value}`."""

_NO_VALUE: Mapping[ActionKind, str] = MappingProxyType({_K.SET_LIGHT: _WORDS[_K.TURN_ON]})
"""What an action is said as when nothing is sent with it: a `set_light` of an on/off lamp."""

_CHANGE = "change {what}"
"""What is said when the targets are sent different values: no one number would be true."""

_THINGS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "light": ("a light", "lights"),
        "scene": ("a scene", "scenes"),
        "media_player": ("a media player", "media players"),
        "climate": ("a thermostat", "thermostats"),
        "cover": ("a cover", "covers"),
        "vacuum": ("a vacuum", "vacuums"),
    }
)
_ANYTHING = ("a thing", "things")

_FEW = 3
"""The most things, and the most rooms, that are named one by one."""


def what_to_do(
    work: ProposedWork,
    entities: Sequence[Entity],
    calls: Sequence[ServiceCall],
    readable: Iterable[Entity],
    snapshot: HouseSnapshot,
) -> str:
    """What a yes would do, to follow "Shall I" or "to": "turn off the lights in the Lounge".

    `entities` are the targets that would be sent something, `calls` what they would be sent, and
    `readable` ALL that the client may read.
    """
    if isinstance(work, RoutineRun):
        return f"run {work.routine.replace('_', ' ')}"
    rooms = {area.area_id: area.name for area in snapshot.areas.values() if _sayable(area.name)}
    what = _what(entities, readable, rooms)
    if isinstance(work, SceneRun):
        return f"set {what} as {'it was' if len(entities) == 1 else 'they were'} saved"
    template = _WORDS[work.kind]
    if "{value}" in template and not any(call.data for call in calls):
        template = _NO_VALUE.get(work.kind, _CHANGE)
    value = _value(calls) if "{value}" in template else ""
    return (_CHANGE if value is None else template).format(what=what, value=value)


def _what(
    entities: Sequence[Entity], readable: Iterable[Entity], rooms: Mapping[AreaId, str]
) -> str:
    """The targets as a person would say them: all of a room, a few by name, else a number."""
    areas = {entity.area_id for entity in entities}
    one, many = _kind_of_thing(entities)
    if len(entities) > 1 and _is_all_of_a_room(entities, readable):
        where = _in_rooms(areas, rooms)
        if where:
            return f"the {many}{where}"
    names = [_name(entity) for entity in entities]
    if len(names) > _FEW or None in names or len(set(names)) < len(names):
        counted = one if len(names) == 1 else f"{len(names)} {many}"
        return f"{counted}{_in_rooms(areas, rooms)}"
    said = [name for name in names if name is not None]
    if len(areas) > 1:
        return _listed([n + _in_own_room(n, e, rooms) for n, e in zip(said, entities, strict=True)])
    # One room for all of them is said once, after the last, unless every name says it already.
    last = max((_in_own_room(n, e, rooms) for n, e in zip(said, entities, strict=True)), key=len)
    return f"{_listed(said)}{last}"


def _is_all_of_a_room(entities: Sequence[Entity], readable: Iterable[Entity]) -> bool:
    """Whether the targets are everything of ONE kind in ONE room, as far as the client can see."""
    first, targets = entities[0], {entity.entity_id for entity in entities}
    if {(entity.domain, entity.area_id) for entity in entities} != {(first.domain, first.area_id)}:
        return False
    there = (e for e in readable if (e.domain, e.area_id) == (first.domain, first.area_id))
    return all(e.entity_id in targets or not _is_a_thing(e) for e in there)


def _is_a_thing(entity: Entity) -> bool:
    """Whether a person would count it: no group, nothing the owner hid, no setting of a device."""
    group = entity.ref.platform == GROUP_PLATFORM
    return not (group or entity.hidden or entity.entity_category)


def _kind_of_thing(entities: Sequence[Entity]) -> tuple[str, str]:
    """One of these, and several of them, when they are all of one kind."""
    domains = {entity.domain for entity in entities}
    return _THINGS.get(domains.pop(), _ANYTHING) if len(domains) == 1 else _ANYTHING


def _name(entity: Entity) -> str | None:
    """Its name with an article, or None for one that cannot be said."""
    name = entity.name
    if not _sayable(name) or name == entity.entity_id:
        return None
    first = name.split()[0].casefold().replace("\u2019", "'")
    owned = first.endswith(("'s", "s'")) or first in {"the", "my", "our"}
    return name if owned else f"the {name}"


def _sayable(name: str) -> bool:
    """Whether a name may stand in a sentence: a line as a routine's phrase is, with a word in it.

    One printable line, of no more characters than a phrase has: a name is written by whoever set
    the device up, and a paragraph in its place would BE the question.
    """
    return is_routine_phrase(name)


def _in_own_room(name: str, entity: Entity, rooms: Mapping[AreaId, str]) -> str:
    """Say its room after `name`, or nothing when the name does so itself ("the Lounge Lamp")."""
    room = None if entity.area_id is None else rooms.get(entity.area_id)
    if room is None or f" {room.casefold()} " in f" {name.casefold()} ":
        return ""
    return f" in {_the(room)}"


def _in_rooms(areas: Iterable[AreaId | None], rooms: Mapping[AreaId, str]) -> str:
    """Say all the rooms, by name or by how many; nothing when one of them has no name to say."""
    ids = list(areas)
    names = sorted(rooms[area] for area in ids if area is not None and area in rooms)
    if len(names) != len(ids):
        return ""
    return f" in {len(names)} rooms" if len(names) > _FEW else f" in {_listed(map(_the, names))}"


def _the(room: str) -> str:
    return room if room.casefold().startswith("the ") else f"the {room}"


def _listed(names: Iterable[str]) -> str:
    """Join `names` as a person lists them: commas, then an "and" before the last."""
    *rest, last = names
    return f"{', '.join(rest)} and {last}" if rest else last


def _value(calls: Sequence[ServiceCall]) -> str | None:
    """What would be sent, said: "40 percent", "21 degrees". None when the targets differ in it."""
    sent: dict[str, JsonValue] = {}
    for call in calls:
        for key, value in call.data.items():
            if sent.setdefault(key, value) != value:
                return None
    return _listed(_said(key, value) for key, value in sorted(sent.items()))


def _said(key: str, value: JsonValue) -> str:
    """One datum of a call in words, by the name of its field in Home Assistant."""
    if isinstance(value, int | float) and key in _UNITS:
        times, unit = _UNITS[key]
        return f"{round(value * times, 1):g} {unit}"
    if isinstance(value, str):  # a thermostat's mode, one of the service table's own words
        return value.replace("_", " ")
    color = rgb_of(value)
    return next((name for name, rgb in COLOR_NAMES.items() if rgb == color), "another colour")


_UNITS: Mapping[str, tuple[float, str]] = MappingProxyType(
    {
        "brightness_pct": (1, "percent"),
        "volume_level": (100, "percent"),
        "position": (1, "percent"),
        "color_temp_kelvin": (1, "kelvin"),
        "temperature": (1, "degrees"),
    }
)
"""How a number is said, by its field: what to multiply it by, and its unit."""
