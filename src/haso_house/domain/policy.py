"""The owner's rules as data: the NEVER list and the policy document (clamps, routines, audits)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace
from enum import StrEnum

from haso_house.domain.actions import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_WITNESS_MAX_ENTITIES,
    ActionKind,
)
from haso_house.domain.challenges import DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId, RoutineId
from haso_house.domain.services import HouseService
from haso_house.domain.weather import WeatherConfig

# ------------------------------------------------------------------------------------------------
# The NEVER list: what no client, operators included, can ever actuate.
#
# The policy engine and the lowest actuation layer both call `NeverRules.match` on the same
# object, which is why rule data and matching live here, below both. Rules are keyed by what
# survives a rename, never by entity id.
# ------------------------------------------------------------------------------------------------

CRITICAL_LABEL = LabelId("critical_power")
"""Entities carrying this label are NEVER actuated (the plug the server itself runs from)."""

NEVER_SERVICE_DOMAINS = frozenset(
    {
        "alarm_control_panel",
        "automation",
        "backup",
        "button",
        "camera",
        "device_tracker",
        "hassio",
        "homeassistant",
        "lock",
        "matter",
        "mqtt",
        "python_script",
        "rest_command",
        "shell_command",
        "siren",
        "update",
        "valve",
        "zha",
        "zwave_js",
    }
)
"""Service domains the actuation path must never emit.

None appears in `HouseService`, so they are unrepresentable; a test keeps the sets disjoint.
"""


@dataclass(frozen=True, slots=True)
class NeverRule:
    """One entry of the NEVER list. An entity matches when EVERY given criterion holds.

    Attributes:
        rule_id: Stable name, shown in audit records and in `policy_explain`.
        unclassified: Also match an entity with NO device class, so the rule fails closed.
        unique_id: Requires `platform`; together they pin one entity through renames.

    Raises:
        InvalidValueError: No criterion, a unique id without its platform, or `unclassified`
            without device classes.
    """

    rule_id: str
    domain: str | None = None
    device_classes: frozenset[str] = frozenset()
    unclassified: bool = False
    label: LabelId | None = None
    platform: str | None = None
    unique_id: str | None = None

    def __post_init__(self) -> None:
        if not (self.domain or self.device_classes or self.label or self.platform):
            raise InvalidValueError(f"never rule {self.rule_id!r} would match every entity")
        if self.unique_id is not None and self.platform is None:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unique_id needs a platform")
        if self.unclassified and not self.device_classes:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unclassified needs classes")

    def matches(self, entity: Entity) -> bool:
        """Whether `entity` falls under this rule."""
        return (
            (self.domain is None or entity.domain == self.domain)
            and self._matches_device_class(entity.device_class)
            and (self.label is None or self.label in entity.labels)
            and (self.platform is None or entity.ref.platform == self.platform)
            and (self.unique_id is None or entity.ref.unique_id == self.unique_id)
        )

    def _matches_device_class(self, device_class: str | None) -> bool:
        if not self.device_classes:
            return True
        return device_class in self.device_classes or (self.unclassified and device_class is None)


BUILT_IN_NEVER: tuple[NeverRule, ...] = (
    NeverRule("builtin.lock", domain="lock"),
    NeverRule("builtin.alarm_panel", domain="alarm_control_panel"),
    NeverRule(
        "builtin.entry_cover",
        domain="cover",
        device_classes=frozenset({"garage", "door", "gate"}),
        unclassified=True,
    ),
    NeverRule("builtin.camera", domain="camera"),
    NeverRule("builtin.device_tracker", domain="device_tracker"),
    NeverRule("builtin.person", domain="person"),
    NeverRule("builtin.siren", domain="siren"),
    NeverRule("builtin.valve", domain="valve"),
    NeverRule("builtin.button", domain="button"),
    NeverRule("builtin.automation", domain="automation"),
    NeverRule("builtin.update", domain="update"),
    NeverRule("builtin.critical_power", label=CRITICAL_LABEL),
)
"""The hard-coded part of the NEVER list. policy.yaml can add rules; nothing can remove these.

`builtin.entry_cover` fails closed: a cover with NO device class counts as a way into the house.
"""


@dataclass(frozen=True, slots=True)
class NeverRules:
    """The complete NEVER list: the built-in rules followed by the policy document's additions.

    Build it with `NeverRules.with_additions`; the plain constructor adds no built-in rules.
    """

    rules: tuple[NeverRule, ...]

    @classmethod
    def with_additions(cls, additions: tuple[NeverRule, ...] = ()) -> NeverRules:
        """Return the built-in rules plus `additions`. The built-in rules always come first."""
        return cls(BUILT_IN_NEVER + additions)

    def match(self, entity: Entity) -> NeverRule | None:
        """Return the first rule `entity` falls under, or None when it may be considered."""
        return next((rule for rule in self.rules if rule.matches(entity)), None)


# ------------------------------------------------------------------------------------------------
# The policy document: the owner's rules, as data.
# ------------------------------------------------------------------------------------------------

_S = HouseService

KEY_ALONE_SERVICES = frozenset(
    {
        _S.LIGHT_TURN_ON,
        _S.LIGHT_TURN_OFF,
        _S.SCENE_TURN_ON,
        _S.MEDIA_PLAY,
        _S.MEDIA_PAUSE,
        _S.MEDIA_STOP,
        _S.MEDIA_NEXT,
        _S.MEDIA_PREVIOUS,
        _S.MEDIA_VOLUME_SET,
        _S.MEDIA_VOLUME_MUTE,
        _S.CLIMATE_SET_TEMPERATURE,
    }
)
"""The reversible, bounded-harm services a key alone may ever reach. Not configurable.

`script.turn_on` joins only for a routine the policy document marks `key_alone`.
"""

CLAMPED_KEY_ALONE_SERVICES = frozenset({_S.MEDIA_VOLUME_SET, _S.CLIMATE_SET_TEMPERATURE})
"""Key-alone services whose number is bounded only by a clamp of policy.yaml.

With NO applicable clamp such a call needs a witness, so an empty policy file is safe.
"""

WITNESS_LABEL = LabelId("haso_witness")
"""Entities carrying this label always need a witness, whatever their domain or area."""


@dataclass(frozen=True, slots=True)
class NumericClamp:
    """Bounds for a numeric value, applied server-side before anything is approved.

    Bounds are in the unit of the ACTION's value (percent, the house's temperature unit).

    Attributes:
        maximum: Highest value sent when the person did not say the number themselves.
        stated_maximum: Highest value when the transcript has the number; None means `maximum`.
        entity: Restrict the clamp to one entity; None applies it to every target of `kind`.

    Raises:
        InvalidValueError: Not `minimum <= maximum <= stated_maximum`.
    """

    clamp_id: str
    kind: ActionKind
    minimum: float
    maximum: float
    stated_maximum: float | None = None
    entity: EntityRef | None = None

    def __post_init__(self) -> None:
        top = self.maximum if self.stated_maximum is None else self.stated_maximum
        if not self.minimum <= self.maximum <= top:
            raise InvalidValueError(f"clamp {self.clamp_id!r}: need minimum <= maximum <= stated")


MAX_ROUTINES = 40
"""The most routines one policy declares. `run_routine` names every one of them to a model, so
its description, schema included, stays under the length docs/CONTRACTS.md section 3.1 promises
even with the longest ids and `about` lines."""

MAX_ROUTINE_ABOUT_LENGTH = 100
"""The most characters of a routine's `about`, the line `run_routine` shows beside its id."""


def is_one_line(text: str, most: int) -> bool:
    """Whether `text` is ONE printable line of 1 to `most` characters, in any script.

    Every character is printable as `str.isprintable` has it (a letter, mark, number, punctuation
    mark or symbol) or a space of any width (a no-break space, an ideographic one). Nothing else:
    no line break of any kind, no tab or other control character, no format character (a
    zero-width joiner, a direction mark) and no private-use, surrogate or unassigned code point.
    """
    return 0 < len(text) <= most and all(
        char.isprintable() or unicodedata.category(char) == "Zs" for char in text
    )


@dataclass(frozen=True, slots=True)
class Routine:
    """A named whole-house routine: one audited script, by rename-proof reference.

    `key_alone` is True only for a routine that is safe with no witness; the default is WITNESS.
    `about` is the owner's own line on what the routine does: the description of `run_routine`
    shows it beside the id, and nothing else of the routine.

    Raises:
        InvalidValueError: An `about` that is not one printable line of at most
            `MAX_ROUTINE_ABOUT_LENGTH` characters.
    """

    routine_id: RoutineId
    script: EntityRef
    say: str
    key_alone: bool = False
    about: str | None = None

    def __post_init__(self) -> None:
        if self.about is not None and not is_one_line(self.about, MAX_ROUTINE_ABOUT_LENGTH):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: about must be one printable line of at most "
                f"{MAX_ROUTINE_ABOUT_LENGTH} characters"
            )


@dataclass(frozen=True, slots=True)
class SoftConfirmPolicy:
    """When a KEY_ALONE action still asks the client for a soft confirmation."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


class ManyWithoutWitness(StrEnum):
    """What a client with NO witness is told when ONLY the count of a call asks for one."""

    ASK = "ask"
    """A soft confirmation that says how many: the person is at home, and can say yes."""

    REFUSE = "refuse"
    """`witness_unavailable`, with a sentence that says how many, and how many would do."""


@dataclass(frozen=True, slots=True)
class EntityLimits:
    """How many entities ONE call may touch: the blast radius the owner chose in policy.yaml.

    What is counted is what Home Assistant would act on: a group is its members, each once.
    More than `witness_max_entities` is refused, never trimmed. `many_without_witness` only
    ever concerns a call that the COUNT ALONE raised, from a client with no witness set up.

    Raises:
        InvalidValueError: `key_alone_max_entities` outside 1..32, or `witness_max_entities`
            below it or above 64.
    """

    key_alone_max_entities: int = DEFAULT_KEY_ALONE_MAX_ENTITIES
    witness_max_entities: int = DEFAULT_WITNESS_MAX_ENTITIES
    many_without_witness: ManyWithoutWitness = ManyWithoutWitness.ASK

    def __post_init__(self) -> None:
        alone, most = self.key_alone_max_entities, self.witness_max_entities
        if not 1 <= alone <= HARD_KEY_ALONE_MAX_ENTITIES:
            raise InvalidValueError(f"key_alone_max_entities: 1 to {HARD_KEY_ALONE_MAX_ENTITIES}")
        if not alone <= most <= HARD_WITNESS_MAX_ENTITIES:
            raise InvalidValueError(
                f"witness_max_entities: key_alone_max_entities to {HARD_WITNESS_MAX_ENTITIES}"
            )

    @property
    def most_on_a_yes(self) -> int:
        """The most one call may touch once its client said yes: what a key-alone approval holds."""
        return min(self.witness_max_entities, HARD_KEY_ALONE_MAX_ENTITIES)

    def lowered_to(self, own: int | None) -> EntityLimits:
        """These limits as ONE client meets them: its own cap can lower the key's, never raise."""
        if own is None or own >= self.key_alone_max_entities:
            return self
        return replace(self, key_alone_max_entities=own)


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    """The parsed content of policy.yaml; `serial` increases with every edit.

    `never` only adds to the built-in list; a scene outside `audited_scenes` is out of scope.

    Raises:
        InvalidValueError: `challenge_ttl_s` outside (0, `MAX_CHALLENGE_TTL_S`] seconds, or more
            than `MAX_ROUTINES` routines.
    """

    serial: int
    never: tuple[NeverRule, ...] = ()
    clamps: tuple[NumericClamp, ...] = ()
    routines: tuple[Routine, ...] = ()
    audited_scenes: frozenset[EntityRef] = frozenset()
    soft_confirm: SoftConfirmPolicy = field(default_factory=SoftConfirmPolicy)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S
    limits: EntityLimits = field(default_factory=EntityLimits)
    weather: WeatherConfig | None = None

    def __post_init__(self) -> None:
        if not 0 < self.challenge_ttl_s <= MAX_CHALLENGE_TTL_S:
            raise InvalidValueError(f"challenge_ttl_s must be in (0, {MAX_CHALLENGE_TTL_S}]")
        if len(self.routines) > MAX_ROUTINES:
            raise InvalidValueError(f"at most {MAX_ROUTINES} routines")

    def routine(self, routine_id: RoutineId) -> Routine | None:
        """Return the routine with this id, or None when the document declares none."""
        return next((r for r in self.routines if r.routine_id == routine_id), None)


@dataclass(frozen=True, slots=True)
class AuditedTargets:
    """The scripts and scenes the owner has reviewed: the only ones that can ever be turned on.

    The composition root builds ONE object and hands it to both enforcement layers.
    """

    scripts: frozenset[EntityRef]
    scenes: frozenset[EntityRef]

    @classmethod
    def of(cls, document: PolicyDocument) -> AuditedTargets:
        """Collect the reviewed scripts and scenes of a policy document."""
        scripts = frozenset(routine.script for routine in document.routines)
        return cls(scripts=scripts, scenes=document.audited_scenes)

    def permits(self, service: HouseService, entity: Entity) -> bool:
        """Whether `service` may run on `entity`. Only scripts and scenes are restricted here."""
        if service is HouseService.SCRIPT_TURN_ON:
            return entity.ref in self.scripts
        if service is HouseService.SCENE_TURN_ON:
            return entity.ref in self.scenes
        return True
