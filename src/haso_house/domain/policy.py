"""The owner's rules as data: the NEVER list and the policy document (clamps, routines, audits)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.actions import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_WITNESS_MAX_ENTITIES,
    NumericClamp,
)
from haso_house.domain.challenges import DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId, RoutineId
from haso_house.domain.location import LocationConfig
from haso_house.domain.routine_names import (
    MAX_ROUTINES,
    MAX_TIMED_ROUTINES,
    Routine,
    RoutineNames,
)
from haso_house.domain.services import HouseService
from haso_house.domain.spoken import SpokenConfig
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

    @property
    def singles_out(self) -> bool:
        """Whether the rule is about particular things (a label, a platform), not a whole kind."""
        return self.label is not None or self.platform is not None

    def matches(self, entity: Entity) -> bool:
        """Whether `entity` falls under this rule, or the switch it shows does.

        For that switch only a rule that `singles_out`: "never a switch" does not mean the lamp on
        a plug that the owner made a light, and a pin of that plug does.
        """
        return self._fits(entity) or (
            entity.shows is not None and self.singles_out and self._fits(entity.shows)
        )

    def _fits(self, entity: Entity) -> bool:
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

With NO applicable clamp such a call needs a witness, so an empty policy file is safe. A light's
colour temperature is such a number too, inside `light.turn_on`: `set_color_temp` bounds it.
"""

WITNESS_LABEL = LabelId("haso_witness")
"""Entities carrying this label always need a witness, whatever their domain or area."""


HARD_MAX_AGENT_SCENES = 40
"""The most agent scenes any policy.yaml may let the server keep: `run_scene` names each one to
a model, so its description stays bounded as `run_routine`'s does."""


@dataclass(frozen=True, slots=True)
class SoftConfirmPolicy:
    """When a KEY_ALONE action still asks the client for a soft confirmation."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


class ManyWithoutWitness(StrEnum):
    """What a client with NO witness is told when ONLY the count of a call asks for one."""

    ASK = "ask"
    """A soft confirmation that says how many: only the number is in the way, and a yes will do."""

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
    `scenes_hold` has the domains an audited scene was reviewed to set, where they are not lights.
    `weather` and `location` each switch one read of the voice mount on, or leave it unlisted.
    `colors_key_alone` (`colors: {key_alone: true}`) lets a key alone give a light a colour.
    `max_agent_scenes` (`agent_scenes: {max_scenes: N}`) lets voice nodes keep up to N agent
    scenes; None, a file that says nothing, keeps none, and the two scene tools are not listed.
    `spoken` is the language and time zone of the words read results carry beside their values.

    Raises:
        InvalidValueError: `challenge_ttl_s` outside (0, `MAX_CHALLENGE_TTL_S`] seconds, more
            than `MAX_ROUTINES` routines, more than `MAX_TIMED_ROUTINES` with a length, two that
            share a name (`RoutineNames`), one that says `{until}` when there is no language or
            time zone to say it in, or a `max_agent_scenes` outside 1..`HARD_MAX_AGENT_SCENES`.
    """

    serial: int
    never: tuple[NeverRule, ...] = ()
    clamps: tuple[NumericClamp, ...] = ()
    routines: tuple[Routine, ...] = ()
    audited_scenes: frozenset[EntityRef] = frozenset()
    scenes_hold: Mapping[EntityRef, frozenset[str]] = field(default=MappingProxyType({}))
    soft_confirm: SoftConfirmPolicy = field(default_factory=SoftConfirmPolicy)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S
    limits: EntityLimits = field(default_factory=EntityLimits)
    weather: WeatherConfig | None = None
    location: LocationConfig | None = None
    colors_key_alone: bool = False
    max_agent_scenes: int | None = None
    spoken: SpokenConfig = field(default_factory=SpokenConfig)

    def __post_init__(self) -> None:
        if not 0 < self.challenge_ttl_s <= MAX_CHALLENGE_TTL_S:
            raise InvalidValueError(f"challenge_ttl_s must be in (0, {MAX_CHALLENGE_TTL_S}]")
        if len(self.routines) > MAX_ROUTINES:
            raise InvalidValueError(f"at most {MAX_ROUTINES} routines")
        lengths = [routine.length for routine in self.routines if routine.length is not None]
        if len(lengths) > MAX_TIMED_ROUTINES:
            raise InvalidValueError(f"at most {MAX_TIMED_ROUTINES} routines with a length")
        if any(length.says_until for length in lengths) and not self.tells_time:
            raise InvalidValueError("a length that says {until} needs a language and a time zone")
        scenes = self.max_agent_scenes
        if scenes is not None and not 1 <= scenes <= HARD_MAX_AGENT_SCENES:
            raise InvalidValueError(f"max_agent_scenes must be 1 to {HARD_MAX_AGENT_SCENES}")
        RoutineNames.of(self.routines)  # a sentence must never name two routines

    @property
    def timezone(self) -> str | None:
        """The IANA zone a time is said in: `spoken`'s own, else the weather's; None without."""
        weather = self.weather
        return self.spoken.timezone or (None if weather is None else weather.timezone)

    @property
    def tells_time(self) -> bool:
        """Whether a time can be said at all: in a language, and in the house's own zone."""
        return self.spoken.language is not None and self.timezone is not None

    def routine(self, routine_id: RoutineId) -> Routine | None:
        """Return the routine with this id, or None when the document declares none."""
        return next((r for r in self.routines if r.routine_id == routine_id), None)
