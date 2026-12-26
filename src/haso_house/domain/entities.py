"""The house as the registry describes it: entities, areas, states and the immutable snapshot."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import (
    EMPTY_OBJECT,
    AreaId,
    EntityId,
    HaConnectionId,
    JsonObject,
    LabelId,
    entity_domain,
)

UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})
"""State strings that mean "the device is not answering", whatever its domain."""

GROUP_PLATFORM = "group"
"""Home Assistant's own group platform: its entity forwards every call to its members."""

PRIVATE_LABEL = LabelId("haso_private")
"""What an entity with this label SAYS is a person's own: what was said, or where somebody is.

No client is told it but one whose entry names the entity under `shared`, and no operator at all.
It changes nothing of who may ACT on it.
"""


@dataclass(frozen=True, slots=True)
class EntityRef:
    """The identity of an entity that survives a rename: domain, integration platform, unique id.

    All three are needed: integrations reuse one unique id across domains (a relay's light and its
    power sensor).
    """

    domain: str
    platform: str
    unique_id: str


@dataclass(frozen=True, slots=True)
class Entity:
    """One entity of the house, with Home Assistant's inheritance already applied.

    Attributes:
        area_id: Effective area: the entity's own, else its device's, else that device's parent's.
        labels: Effective labels: the entity's own, its device's and that device's parent's, and
            for a switch shown as a light all of the switch's.
        device_class: None when unknown; rules that key on it treat None as the dangerous case.
        device_id: Opaque; only gives sentence recognition the area of a client's anchor device.
        hidden: `hidden_by` is `user`: the owner hid it. One that Home Assistant hid (a light
            group's member, the switch behind a "show as" light) is not: people still say its
            name. It leaves the name out of the vocabulary, the thing out of what a question
            counts, and changes no permission.
        entity_category: "config" or "diagnostic": a setting or a health reading, not a thing a
            person names; None for everything else. Left out as a hidden one is. And its room
            alone does not have a "config" one read (`policy/checks.py`, `may_read`).
        parent_device_id: Opaque too: the device that the entity's own is a channel (a CHILD) of.
        shows: The switch that this light (cover, fan) SHOWS, whose power it is; None for any other
            entity. The NEVER list reads it: what the owner said of that switch holds here.

    Raises:
        InvalidValueError: `ref` names another domain than `entity_id` does.
    """

    entity_id: EntityId
    ref: EntityRef
    name: str
    area_id: AreaId | None = None
    labels: frozenset[LabelId] = frozenset()
    aliases: tuple[str, ...] = ()
    device_class: str | None = None
    supported_features: int = 0
    device_id: str | None = None
    hidden: bool = False
    entity_category: str | None = None
    parent_device_id: str | None = None
    shows: Entity | None = None

    def __post_init__(self) -> None:
        if self.ref.domain != entity_domain(self.entity_id):
            raise InvalidValueError(f"{self.entity_id} cannot carry a {self.ref.domain} reference")

    @property
    def domain(self) -> str:
        """The entity's domain (`light`, `cover`, ...)."""
        return entity_domain(self.entity_id)

    @property
    def is_private(self) -> bool:
        """Whether the owner labelled what it says a person's own (`PRIVATE_LABEL`)."""
        return PRIVATE_LABEL in self.labels

    def shares_device_with(self, other: Entity) -> bool:
        """Whether both belong to one device, the channels of a relay counted as that relay.

        Never compare `device_id` for it: the gate and the lamp of one gate controller can each
        have a device of their own, and the parent alone says that they are one box.
        """
        mine = self.parent_device_id or self.device_id
        return mine is not None and mine == (other.parent_device_id or other.device_id)

    def supports(self, feature_bit: int) -> bool:
        """Whether every bit of `feature_bit` is set in `supported_features`."""
        return self.supported_features & feature_bit == feature_bit


_VOLUME_SET = 4
"""`MediaPlayerEntityFeature.VOLUME_SET`: the player takes a volume."""

_VOLUME_MUTE = 8
"""`MediaPlayerEntityFeature.VOLUME_MUTE`: the player can mute. Home Assistant's Apple TV
integration, for one, never sets it, for a HomePod or an Apple TV alike."""


def mutes_by_volume(entity: Entity) -> bool:
    """Whether `entity` is a media player that takes a volume and cannot mute.

    Its `mute` is a volume of 0, and its `unmute` sets back the volume it had before.
    """
    return (
        entity.domain == "media_player"
        and entity.supports(_VOLUME_SET)
        and not entity.supports(_VOLUME_MUTE)
    )


@dataclass(frozen=True, slots=True)
class Area:
    """One room or zone of the house.

    Its `labels` protect NOTHING in it: a label counts on a thing or on its device. They are kept
    so that `lint` can tell the owner who put one here.
    """

    area_id: AreaId
    name: str
    aliases: tuple[str, ...] = ()
    labels: frozenset[LabelId] = frozenset()


@dataclass(frozen=True, slots=True)
class EntityState:
    """The state of one entity at one moment; both timestamps are UTC.

    `attributes` are unfiltered: operator-facing code applies the attribute allow-list first.
    """

    entity_id: EntityId
    state: str
    last_changed: datetime
    last_updated: datetime
    attributes: JsonObject = field(default=EMPTY_OBJECT)

    @property
    def is_available(self) -> bool:
        """False when the device behind the entity is not answering."""
        return self.state not in UNAVAILABLE_STATES


# ------------------------------------------------------------------------------------------------
# An immutable picture of the house at one moment.
# ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HouseSnapshot:
    """Registries and states as mirrored from Home Assistant, frozen at `synced_at` (UTC).

    Build one with `HouseSnapshot.build`; `generation` rises by one on every full registry load.
    `unreadable` are entities that Home Assistant has and this server left out: what one is, or
    which labels it wears, could not be read. To whoever asks, there is no such thing.
    """

    entities: Mapping[EntityId, Entity]
    areas: Mapping[AreaId, Area]
    states: Mapping[EntityId, EntityState]
    synced_at: datetime
    connection_id: HaConnectionId
    generation: int
    unreadable: frozenset[EntityId] = frozenset()

    @classmethod
    def build(
        cls,
        *,
        entities: Iterable[Entity],
        areas: Iterable[Area],
        states: Iterable[EntityState],
        synced_at: datetime,
        connection_id: HaConnectionId,
        generation: int = 1,
        unreadable: frozenset[EntityId] = frozenset(),
    ) -> HouseSnapshot:
        """Index the given rows and freeze them."""
        return cls(
            entities=MappingProxyType({entity.entity_id: entity for entity in entities}),
            areas=MappingProxyType({area.area_id: area for area in areas}),
            states=MappingProxyType({state.entity_id: state for state in states}),
            synced_at=synced_at,
            connection_id=connection_id,
            generation=generation,
            unreadable=unreadable,
        )

    def entity(self, entity_id: EntityId) -> Entity | None:
        """Return the entity with this id, or None when the house has no such entity."""
        return self.entities.get(entity_id)

    def state(self, entity_id: EntityId) -> EntityState | None:
        """Return the last known state of an entity, or None when none has been seen."""
        return self.states.get(entity_id)

    def members_of(self, entity_id: EntityId) -> tuple[str, ...] | None:
        """What a group, a scene or a light that stands for others lists in its state NOW.

        None when it lists nothing at all. What is no text in the list is kept, as text that no
        entity has for an id: a list never looks shorter than it is.
        """
        state = self.state(entity_id)
        listed = None if state is None else state.attributes.get("entity_id")
        if not isinstance(listed, Sequence) or isinstance(listed, str):
            return None
        return tuple(str(member) for member in listed)

    def by_ref(self, ref: EntityRef) -> Entity | None:
        """Resolve a rename-proof reference to the entity that carries it today.

        Fails closed: None when no entity, or more than one, carries the reference.
        """
        found = [entity for entity in self.entities.values() if entity.ref == ref]
        return found[0] if len(found) == 1 else None

    def entities_in(self, area_id: AreaId) -> tuple[Entity, ...]:
        """Return every entity whose effective area is `area_id`, ordered by entity id."""
        found = [entity for entity in self.entities.values() if entity.area_id == area_id]
        return tuple(sorted(found, key=lambda entity: entity.entity_id))

    def areas_called(self, text: str) -> frozenset[AreaId]:
        """Every area that goes by `text`: its name or one of its aliases, in any case.

        An area's id counts only when nothing is CALLED `text`: a renamed area keeps its old id,
        which may be another room's name by now. Only when neither matches, an area whose name or
        alias has the same `singular_key` as `text` does ("kitchens", "Bedroom" for "bedrooms"),
        unless that key `may_mean_more` (none then: "bedrooms" beside a "Guest Bedroom").
        """
        wanted = folded(text)
        areas = self.areas.values()
        called = frozenset(a.area_id for a in areas if wanted in _area_names(a))
        by_id = frozenset(a.area_id for a in areas if wanted == folded(a.area_id))
        if called or by_id:
            return called or by_id
        key = singular_key(wanted)
        keys = {a.area_id: {singular_key(n) for n in _area_names(a)} for a in areas}
        joined = frozenset(area_id for area_id, its in keys.items() if key in its)
        rest = (k for area_id, its in keys.items() if area_id not in joined for k in its)
        return frozenset() if may_mean_more(key, rest) else joined

    def with_state(self, state: EntityState) -> HouseSnapshot:
        """Return a copy in which one entity's state is replaced; registries are shared."""
        states = dict(self.states)
        states[state.entity_id] = state
        return HouseSnapshot(
            entities=self.entities,
            areas=self.areas,
            states=MappingProxyType(states),
            synced_at=self.synced_at,
            connection_id=self.connection_id,
            generation=self.generation,
            unreadable=self.unreadable,
        )


def _area_names(area: Area) -> frozenset[str]:
    return frozenset(folded(name) for name in (area.name, *area.aliases))


def folded(text: str) -> str:
    """Fold case and white space, so that "Living  Room" and "living room" compare equal."""
    return " ".join(text.casefold().split())


_SINGULAR_MIN_LETTERS = 4
"""A shorter word is never made singular: "bus", "gas" and "his" are not plurals of anything."""

_DROP_ES = ("sses", "shes", "ches", "xes", "zes")
"""Plurals that add "es" to a word ending in a hiss: glasses, dishes, switches, boxes, quizzes."""

_KEEP = ("ss", "us", "is")
"""Singular words that end in "s" all the same: glass, status, axis."""

_SPOKEN_WORD = re.compile(r"(?<!\S)(?P<lead>[^\w\s]*)(?P<core>\S*?)(?P<trail>[^\w\s]*)(?!\S)")
"""A word of a sentence between white space: the marks before it, the word, the marks after it."""


def singular_key(text: str) -> str:
    """Return `folded` text with every word made singular by English plural rules.

    A comparison key, not a correction: the same rule applied to BOTH sides lets "lounge lamps"
    meet "Lounge Lamp", and "lounge blind" meet "Lounge Blinds", while neither side has to be the
    one that is right. English only: "lights", "batteries", "glasses" and "switches" come back as
    "light", "battery", "glass" and "switch"; a word of fewer than four letters, or with anything
    but letters ("what's", "tv2"), or that ends in "ss", "us" or "is" ("status") stays as it is.
    The key is never longer than `text`, and making it again changes nothing. Whoever compares
    with it compares exactly first: two different names may share one key.
    """
    return " ".join(_singular_word(word) for word in text.split())


def may_mean_more(key: str, other_keys: Iterable[str]) -> bool:
    """Whether a `singular_key` of ONE word also stands, as a word, in one of `other_keys`.

    `other_keys` are the singular keys of the names a lenient match did NOT join. "lights" made
    "light" equals a bare "Light", yet also stands in "Under Cabinet Lights": said in the plural,
    one word most likely meant all of them, so whoever matches leniently then matches nothing.
    A key of two words or more is a name ("lounge lamps"), and is never held back so.
    """
    return " " not in key and any(key in other.split() for other in other_keys)


def singular_sentence(text: str) -> str:
    """Return `text` with each word made singular as `singular_key` does, and nothing else.

    Each word keeps its letter case ("Lights" becomes "Light"), and the punctuation around it and
    the white space between words stay as they were. English only, like `singular_key`.
    """
    return _SPOKEN_WORD.sub(
        lambda word: word["lead"] + _singular_word(word["core"]) + word["trail"], text
    )


def _singular_word(word: str) -> str:
    """Make ONE word singular by the English rules of `singular_key`, keeping its letter case."""
    if len(word) < _SINGULAR_MIN_LETTERS or not word.isalpha():
        return word
    ending = word[-4:].lower()
    if ending.endswith("ies"):
        return word[:-3] + ("Y" if word[-3].isupper() else "y")
    if ending.endswith(_DROP_ES):
        return word[:-2]
    if ending.endswith(_KEEP) or not ending.endswith("s"):
        return word
    return word[:-1]
