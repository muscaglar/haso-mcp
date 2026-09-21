"""The intent table: which built-in intents the fast path can plan, and their handlers' filters.

Home Assistant's sentence matcher answers with CANDIDATES. It filters by name, area and domain,
but the handler that would really run adds filters of its own: the domains it serves, a feature
the entity must support, a state it must be in. Each `IntentRow` repeats those filters for one
intent, and `narrow` applies them to the candidates against a `HouseSnapshot`, so that the
entities a plan names are the ones the stock handler would have acted on.

An intent without a row (a timer, a question, a greeting) is not something the fast path acts on.
A row only says what a sentence MEANS. Whether the caller may do it is decided later, by the
policy engine, on the explicit entities the plan carries. Nothing here applies policy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain.actions import ActionKind
from haso_house.domain.entities import UNAVAILABLE_STATES, Entity
from haso_house.domain.ids import EntityId
from haso_house.domain.snapshot import HouseSnapshot

PERCENT = "%"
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

A handler REQUIRES a state, and `skip_states` can only say which states it does not accept. The
vocabulary closes that gap: a state string of an integration's own making (`sleeping`) is in
neither set, and is dropped as the real handler would drop it, instead of slipping through.
"""


@dataclass(frozen=True, slots=True)
class IntentRow:
    """One built-in intent the fast path can plan, with the filters its stock handler applies.

    Attributes:
        intent: Home Assistant's name of the intent (`HassTurnOn`).
        kind: What a sentence of this intent asks for.
        domains: The entity domains this intent is planned for. `narrow` drops a candidate of
            any other domain. Home Assistant's own handler often serves more (it turns off a
            television as readily as a light), so the planner goes further: a sentence that
            matched a target of another domain is not planned at all, because acting on the
            rest would report a different action from the one asked for as done.
        required_features: Feature bits a candidate must support, all of them; 0 requires none.
        skip_states: States in which a candidate is dropped. A handler that REQUIRES a state is
            written as every other state of its domain (see `_only_while`). A row that has any
            keeps a candidate only in a state its domain is known to report (`_KNOWN_STATES`).
        value_slot: The slot that holds the sentence's value; None for an intent without one.
        unit: The unit that slot implies; None when the house decides it (a temperature).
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
        "HassLightSet", ActionKind.SET_BRIGHTNESS, _LIGHT, value_slot="brightness", unit=PERCENT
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
        unit=PERCENT,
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
        unit=PERCENT,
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

No row names the `script` domain: a script runs only as a declared routine, never from a sentence.
"""


def narrow(
    row: IntentRow, candidates: Sequence[Entity], snapshot: HouseSnapshot
) -> tuple[Entity, ...]:
    """Keep the candidates the stock handler of `row` would act on, in order, each one once.

    Every entity returned is the SNAPSHOT's own record of it, so a candidate the snapshot does
    not hold is dropped, and features are read from the picture policy will be shown. A row with
    `skip_states` fails closed: it also drops a candidate whose state the snapshot does not
    know, or whose state is not one its domain is known to report, because a state the handler
    requires cannot be shown to hold. Pure; applies no policy.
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
