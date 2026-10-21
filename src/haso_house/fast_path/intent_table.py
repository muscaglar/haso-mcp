"""The intent table: which built-in intents the fast path can plan, and their handlers' filters.

An intent without a row is not something the fast path acts on. Nothing here applies policy.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain import (
    UNAVAILABLE_STATES,
    ActionKind,
    Entity,
    EntityId,
    HouseSnapshot,
    entity_domain,
)

_PERCENT = "%"
"""The unit of every slot that holds a percentage (brightness, volume, position)."""

# Home Assistant's feature bits, per domain. An entity must support the bit a handler requires.
_COVER_SET_POSITION = 4
_CLIMATE_TARGET_TEMPERATURE = 1
_MEDIA_PAUSE = 1
_MEDIA_VOLUME_SET = 4
_MEDIA_PREVIOUS_TRACK = 16
_MEDIA_NEXT_TRACK = 32
_MEDIA_PLAY = 16384
_VACUUM_RETURN_HOME = 16
_VACUUM_START = 8192

_MEDIA_STATES = frozenset({"off", "on", "idle", "playing", "paused", "standby", "buffering"})
"""Every state a media player can report while its device answers."""

_KNOWN_STATES: Mapping[str, frozenset[str]] = MappingProxyType({"media_player": _MEDIA_STATES})
"""The states a domain is known to report, for every domain that has a row with `skip_states`.

A state of an integration's own making (`sleeping`) is in neither set, so it is dropped, as the
handler that REQUIRES a state would drop it, instead of slipping through.
"""


@dataclass(frozen=True, slots=True)
class IntentRow:
    """One built-in intent the fast path can plan, with the filters its stock handler applies.

    Attributes:
        domains: Often fewer than the stock handler serves; the planner does not plan a sentence
            that matched a target of any other domain.
        required_features: Feature bits a candidate must support, all of them; 0 requires none.
        skip_states: States in which a candidate is dropped. A row that has any keeps a candidate
            only in a state its domain is known to report (`_KNOWN_STATES`).
        unit: The unit `value_slot` implies; None when the house decides it (a temperature).
    """

    intent: str
    kind: ActionKind
    domains: frozenset[str]
    required_features: int = 0
    skip_states: frozenset[str] = frozenset()
    value_slot: str | None = None
    unit: str | None = None


def _only_while(*required: str) -> frozenset[str]:
    """Return the `skip_states` of a media handler that requires one of the `required` states."""
    return (_MEDIA_STATES | UNAVAILABLE_STATES) - frozenset(required)


_LIGHT = frozenset({"light"})
_COVER = frozenset({"cover"})
_CLIMATE = frozenset({"climate"})
_MEDIA = frozenset({"media_player"})
_VACUUM = frozenset({"vacuum"})

_ROWS = (
    IntentRow("HassTurnOn", ActionKind.TURN_ON, frozenset({"light", "scene"})),
    IntentRow("HassTurnOff", ActionKind.TURN_OFF, _LIGHT),
    IntentRow(
        "HassLightSet", ActionKind.SET_BRIGHTNESS, _LIGHT, value_slot="brightness", unit=_PERCENT
    ),
    IntentRow(
        "HassClimateSetTemperature",
        ActionKind.SET_TEMPERATURE,
        _CLIMATE,
        required_features=_CLIMATE_TARGET_TEMPERATURE,
        value_slot="temperature",
    ),
    IntentRow(
        "HassSetVolume",
        ActionKind.SET_VOLUME,
        _MEDIA,
        required_features=_MEDIA_VOLUME_SET,
        skip_states=_only_while("playing"),
        value_slot="volume_level",
        unit=_PERCENT,
    ),
    IntentRow(
        "HassMediaPause",
        ActionKind.MEDIA_PAUSE,
        _MEDIA,
        required_features=_MEDIA_PAUSE,
        skip_states=_only_while("playing"),
    ),
    IntentRow(
        "HassMediaUnpause",
        ActionKind.MEDIA_PLAY,
        _MEDIA,
        required_features=_MEDIA_PLAY,
        skip_states=_only_while("paused"),
    ),
    IntentRow(
        "HassMediaNext",
        ActionKind.MEDIA_NEXT,
        _MEDIA,
        required_features=_MEDIA_NEXT_TRACK,
        skip_states=_only_while("playing"),
    ),
    IntentRow(
        "HassMediaPrevious",
        ActionKind.MEDIA_PREVIOUS,
        _MEDIA,
        required_features=_MEDIA_PREVIOUS_TRACK,
        skip_states=_only_while("playing"),
    ),
    IntentRow("HassOpenCover", ActionKind.OPEN, _COVER),
    IntentRow("HassCloseCover", ActionKind.CLOSE, _COVER),
    IntentRow(
        "HassSetPosition",
        ActionKind.SET_POSITION,
        _COVER,
        required_features=_COVER_SET_POSITION,
        value_slot="position",
        unit=_PERCENT,
    ),
    IntentRow("HassVacuumStart", ActionKind.START, _VACUUM, required_features=_VACUUM_START),
    IntentRow(
        "HassVacuumReturnToBase",
        ActionKind.RETURN_TO_BASE,
        _VACUUM,
        required_features=_VACUUM_RETURN_HOME,
    ),
)

INTENT_TABLE: Mapping[str, IntentRow] = MappingProxyType({row.intent: row for row in _ROWS})
"""Every intent the fast path plans, by Home Assistant's intent name. Anything else is a miss.

No row names the `script` domain: a script runs only as a declared routine, by `run_routine`. A
sentence that names a routine, whole, becomes that call before any planner is asked.
"""


_COVER_ROWS: Mapping[str, IntentRow] = MappingProxyType(
    {
        "HassTurnOn": IntentRow("HassTurnOn", ActionKind.OPEN, _COVER),
        "HassTurnOff": IntentRow("HassTurnOff", ActionKind.CLOSE, _COVER),
    }
)
"""What the on/off intents mean when EVERY candidate is a cover: "open the lounge blind".

Home Assistant's sentences answer a cover with these two; `HassOpenCover` and `HassCloseCover`
are its older names, kept in the table above for an owner's own sentences.
"""


LOOK_SLOTS = frozenset({"color", "temperature"})
"""The slots of `HassLightSet` that give a light a colour or a white (kelvin)."""

_LOOK_ROW = IntentRow("HassLightSet", ActionKind.SET_LIGHT, _LIGHT)
"""What `HassLightSet` means with a colour or a white: `set_light`, with its brightness if any.

Its stock handler sends what the light cannot show as well, for Home Assistant to drop or turn
into something else; `set_light` sends each light what it can take, and says what one could not.
"""


def row_for(
    intent: str, candidates: Sequence[EntityId], slots: Collection[str] = ()
) -> IntentRow | None:
    """Return the row that plans `intent` for these candidates and slots; None when none does."""
    if intent == _LOOK_ROW.intent and not LOOK_SLOTS.isdisjoint(slots):
        return _LOOK_ROW
    if candidates and all(entity_domain(candidate) == "cover" for candidate in candidates):
        return _COVER_ROWS.get(intent) or INTENT_TABLE.get(intent)
    return INTENT_TABLE.get(intent)


def narrow(
    row: IntentRow, candidates: Sequence[Entity], snapshot: HouseSnapshot
) -> tuple[Entity, ...]:
    """Keep the candidates the stock handler of `row` would act on, in order, each one once.

    Returns the SNAPSHOT's own records, so a candidate the snapshot does not hold is dropped.
    A row with `skip_states` fails closed: an unknown state drops the candidate. Pure.
    """
    kept: dict[EntityId, Entity] = {}
    for candidate in candidates:
        entity = snapshot.entity(candidate.entity_id)
        if entity is not None and _passes(row, entity, snapshot):
            kept.setdefault(entity.entity_id, entity)
    return tuple(kept.values())


def _passes(row: IntentRow, entity: Entity, snapshot: HouseSnapshot) -> bool:
    if entity.domain not in row.domains or not entity.supports(row.required_features):
        return False
    return not row.skip_states or _in_an_accepted_state(row, entity, snapshot)


def _in_an_accepted_state(row: IntentRow, entity: Entity, snapshot: HouseSnapshot) -> bool:
    """Whether the snapshot shows `entity` in a known state of its domain that `row` accepts."""
    state = snapshot.state(entity.entity_id)
    known = _KNOWN_STATES.get(entity.domain, frozenset[str]())
    return state is not None and state.state in known - row.skip_states
