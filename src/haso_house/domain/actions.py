"""What a client asks the house to do.

Tiers and their entity limits, action kinds, target selectors, the three actuation requests, and
what Home Assistant says a sentence WOULD do (the fast path's input).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.entities import Entity
from haso_house.domain.envelope import ReasonCode
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    ArgsDigest,
    EntityId,
    IdempotencyKey,
    JsonObject,
    JsonValue,
    RoutineId,
)

# ------------------------------------------------------------------------------------------------
# The three policy tiers and the hard limits that separate them.
# ------------------------------------------------------------------------------------------------

KEY_ALONE_MAX_ENTITIES = 6
"""Most entities one call may touch on the strength of the key alone."""

WITNESS_MAX_ENTITIES = 12
"""Most entities one call may touch at all. A larger target set is refused, never truncated."""


class Tier(StrEnum):
    """How much evidence an action needs, decided server-side on resolved entity ids.

    Tiers are ordered KEY_ALONE < WITNESS < NEVER. Anything a client says about itself can only
    move a request up this order, never down.
    """

    KEY_ALONE = "key_alone"
    """The client's key is enough: its own area, reversible domains, bounded harm."""

    WITNESS = "witness"
    """Needs evidence the server observes itself through Home Assistant."""

    NEVER = "never"
    """Refused for every client, operators included."""

    @property
    def rank(self) -> int:
        """Position in the order KEY_ALONE < WITNESS < NEVER."""
        return _RANK[self]


_RANK = {Tier.KEY_ALONE: 0, Tier.WITNESS: 1, Tier.NEVER: 2}


def strictest(first: Tier, *others: Tier) -> Tier:
    """Return the highest of the given tiers; the tier of a set of entities is its strictest."""
    return max((first, *others), key=lambda tier: tier.rank)


# ------------------------------------------------------------------------------------------------
# What a client asks for: action kinds, target selectors and the three actuation requests.
# ------------------------------------------------------------------------------------------------

MAX_IDEMPOTENCY_KEY_LENGTH = 128
MAX_UTTERANCE_LENGTH = 500
DEFAULT_LANGUAGE = "en-GB"
"""The language of a sentence whose caller names none (BCP 47)."""

ALL_AREAS = "*"
"""The `area` value that means the whole house. No area can be called this.

It only widens what is RESOLVED. Policy then places the result in a tier as always: anything
outside the caller's scopes refuses the request, and more than twelve targets are refused.
"""


class ActionKind(StrEnum):
    """The closed set of things `act` can do. The wire value is the `action` argument.

    A kind says what the person wants, not which service runs: `turn_on` means `light.turn_on` for
    a light and `scene.turn_on` for a scene. The service table maps kind and entity domain to a
    `HouseService`; a pair it does not know is refused as `unsupported_action`.
    """

    TURN_ON = "turn_on"
    """Switch a light on, or activate an audited scene."""

    TURN_OFF = "turn_off"
    """Switch a light off."""

    SET_BRIGHTNESS = "set_brightness"
    """Set a light's brightness; `value` is a percentage, 0 to 100."""

    SET_TEMPERATURE = "set_temperature"
    """Set a thermostat's target; `value` is in the house's temperature unit."""

    SET_HVAC_MODE = "set_hvac_mode"
    """Change a thermostat's mode; `value` is a word such as `heat` or `off`."""

    SET_VOLUME = "set_volume"
    """Set a media player's volume; `value` is a percentage, 0 to 100."""

    MUTE = "mute"
    """Mute a media player."""

    UNMUTE = "unmute"
    """Unmute a media player."""

    MEDIA_PLAY = "media_play"
    """Resume playback."""

    MEDIA_PAUSE = "media_pause"
    """Pause playback."""

    MEDIA_STOP = "media_stop"
    """Stop playback. Media only; a moving cover is stopped with STOP."""

    MEDIA_NEXT = "media_next"
    """Skip to the next track."""

    MEDIA_PREVIOUS = "media_previous"
    """Go back to the previous track."""

    OPEN = "open"
    """Open a cover (a blind, a curtain). Entry covers are on the NEVER list."""

    CLOSE = "close"
    """Close a cover."""

    STOP = "stop"
    """Stop a cover that is moving. Covers only; playback is stopped with MEDIA_STOP."""

    SET_POSITION = "set_position"
    """Move a cover; `value` is a percentage, 0 closed to 100 open."""

    START = "start"
    """Start a vacuum cleaner."""

    RETURN_TO_BASE = "return_to_base"
    """Send a vacuum cleaner back to its dock."""


def args_digest(arguments: JsonObject) -> ArgsDigest:
    """Hash a tool's arguments so that a retry can be recognised and a swap detected.

    The digest is SHA-256 over canonical JSON (sorted keys, no whitespace), so key order and
    formatting do not matter but every value does. The idempotency cache and the challenge ledger
    both bind to it.
    """
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return ArgsDigest(hashlib.sha256(canonical.encode("utf-8")).hexdigest())


def _checked_key(key: IdempotencyKey) -> None:
    if not key or len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise InvalidValueError("idempotency_key must be 1 to 128 characters")


@dataclass(frozen=True, slots=True)
class TargetSelector:
    """How a request names its targets: explicit ids, or a description to resolve.

    Attributes:
        entity_ids: Explicit targets. When given, the other fields are ignored.
        area: An area as a person would say it (name, alias or id), or `ALL_AREAS` for the whole
            house. The CALLER's area is never taken from here; an absent `area` means "my own
            room", decided from the client's key.
        domain: Restrict to one domain (`light`).
        name: An entity name or alias as a person would say it.

    Raises:
        InvalidValueError: More explicit ids than any tier could ever allow.
    """

    entity_ids: tuple[EntityId, ...] = ()
    area: str | None = None
    domain: str | None = None
    name: str | None = None

    def __post_init__(self) -> None:
        if len(self.entity_ids) > WITNESS_MAX_ENTITIES:
            raise InvalidValueError(f"at most {WITNESS_MAX_ENTITIES} explicit entity ids")

    @property
    def is_empty(self) -> bool:
        """True when the selector names nothing at all.

        `act` refuses it (its schema has `minProperties: 1`); `query` reads it as the caller's room.
        """
        return not (self.entity_ids or self.area or self.domain or self.name)

    @property
    def is_whole_house(self) -> bool:
        """True when the selector asks for every area rather than one."""
        return self.area == ALL_AREAS

    def as_arguments(self) -> dict[str, JsonValue]:
        """The selector as canonical tool arguments, with absent fields omitted."""
        fields: dict[str, JsonValue] = {
            "entity_ids": list(self.entity_ids) or None,
            "area": self.area,
            "domain": self.domain,
            "name": self.name,
        }
        return {key: value for key, value in fields.items() if value is not None}


@dataclass(frozen=True, slots=True)
class ActRequest:
    """The arguments of the `act` tool.

    Attributes:
        kind: What to do.
        targets: What to do it to.
        value: A number (brightness, temperature, volume, position) or a word (an HVAC mode).
        unit: The unit the value was given in (`%`, `°C`), when one was.
        idempotency_key: Chosen by the client's harness; a retry re-sends the same key.
    """

    kind: ActionKind
    targets: TargetSelector
    idempotency_key: IdempotencyKey
    value: float | str | None = None
    unit: str | None = None

    def __post_init__(self) -> None:
        _checked_key(self.idempotency_key)

    @property
    def digest(self) -> ArgsDigest:
        """Digest of everything except the idempotency key itself."""
        arguments: dict[str, JsonValue] = {
            "action": self.kind.value,
            "targets": self.targets.as_arguments(),
            "value": self.value,
            "unit": self.unit,
        }
        return args_digest(arguments)


@dataclass(frozen=True, slots=True)
class RoutineRequest:
    """The arguments of the `run_routine` tool: one routine declared in policy.yaml."""

    routine: RoutineId
    idempotency_key: IdempotencyKey

    def __post_init__(self) -> None:
        _checked_key(self.idempotency_key)

    @property
    def digest(self) -> ArgsDigest:
        """Digest of everything except the idempotency key itself."""
        return args_digest({"routine": self.routine})


@dataclass(frozen=True, slots=True)
class UtteranceRequest:
    """The arguments of the `handle_utterance` fast-path tool.

    Attributes:
        text: What speech-to-text heard, verbatim. Never text produced by a language model.
        language: BCP 47 tag, such as `en-GB`.
        idempotency_key: Chosen by the client's harness.

    Raises:
        InvalidValueError: Empty or over-long text, or a bad idempotency key.
    """

    text: str
    idempotency_key: IdempotencyKey
    language: str = field(default=DEFAULT_LANGUAGE)

    def __post_init__(self) -> None:
        _checked_key(self.idempotency_key)
        if not self.text.strip() or len(self.text) > MAX_UTTERANCE_LENGTH:
            raise InvalidValueError(f"text must be 1 to {MAX_UTTERANCE_LENGTH} characters")

    @property
    def digest(self) -> ArgsDigest:
        """Digest of everything except the idempotency key itself."""
        return args_digest({"text": self.text, "language": self.language})


# ------------------------------------------------------------------------------------------------
# Sentence recognition: what Home Assistant WOULD do with an utterance, without doing it.
# ------------------------------------------------------------------------------------------------

_NO_SLOTS: Mapping[str, str] = MappingProxyType({})


class RecognitionSource(StrEnum):
    """What matched the sentence."""

    BUILTIN = "builtin"
    """One of Home Assistant's built-in intent sentences."""

    TRIGGER = "trigger"
    """A sentence trigger of an automation. Never executed by the fast path."""

    NONE = "none"
    """Nothing matched."""


@dataclass(frozen=True, slots=True)
class Recognition:
    """The house's reading of one sentence. Nothing has been executed.

    Attributes:
        source: What matched.
        intent: The matched intent's name (`HassTurnOn`); None when nothing matched.
        slots: Slot values as text (`name`, `area`, `brightness`, ...).
        candidates: Entities the matcher considered targets. CANDIDATES ONLY: the matcher filters
            by name, area and domain but not by the features and states the real handler would
            require, so the fast path filters them again before policy sees them.
    """

    source: RecognitionSource
    intent: str | None = None
    slots: Mapping[str, str] = field(default=_NO_SLOTS)
    candidates: tuple[EntityId, ...] = ()

    @property
    def matched(self) -> bool:
        """True when a built-in intent matched; a trigger match is not actionable."""
        return self.source is RecognitionSource.BUILTIN and self.intent is not None


@dataclass(frozen=True, slots=True)
class FastPathPlan:
    """A recognised sentence turned into a concrete request, ready for the policy engine.

    Produced by the fast path after it filtered the recogniser's candidates against the snapshot
    (domain, supported features, current state). From here the sentence is handled exactly like
    an `act` call with explicit ids, so checked ids equal executed ids.

    Attributes:
        intent: The Home Assistant intent that matched (`HassTurnOn`); reported in `detail`.
        kind: What to do.
        entities: The targets that survived the handler's own filters. Never empty.
        value: The number or word parsed from the intent's value slot, if it has one.
        unit: The unit that slot implies.

    Raises:
        InvalidValueError: No entity; a plan with nothing to act on is a `FastPathMiss`.
    """

    intent: str
    kind: ActionKind
    entities: tuple[Entity, ...]
    value: float | str | None = None
    unit: str | None = None

    def __post_init__(self) -> None:
        if not self.entities:
            raise InvalidValueError("a plan needs at least one entity; report a miss instead")


_MISS_REASONS = frozenset(
    {ReasonCode.NOT_RECOGNISED, ReasonCode.NOT_ACTIONABLE, ReasonCode.NO_MATCH}
)


@dataclass(frozen=True, slots=True)
class FastPathMiss:
    """The fast path has nothing to offer for a sentence; the client falls through to its model.

    Attributes:
        reason: `not_recognised` (no built-in sentence matched), `not_actionable` (it matched a
            sentence trigger, a timer or an intent with no house target) or `no_match` (it
            matched, but no candidate survived the handler's own filters).

    Raises:
        InvalidValueError: A reason that does not belong to the `miss` status.
    """

    reason: ReasonCode

    def __post_init__(self) -> None:
        if self.reason not in _MISS_REASONS:
            raise InvalidValueError(f"{self.reason.value} is not a fast-path miss")
