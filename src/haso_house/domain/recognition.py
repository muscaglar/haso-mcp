"""Sentence recognition: what Home Assistant WOULD do with an utterance, without doing it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.actions import ActionKind
from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId
from haso_house.domain.reasons import ReasonCode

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
