"""The owner's rules as data: the NEVER list and the policy document (clamps, routines, audits)."""

from __future__ import annotations

from dataclasses import dataclass, field

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId, RoutineId
from haso_house.domain.services import HouseService

# ------------------------------------------------------------------------------------------------
# The NEVER list: what no client, operators included, can ever actuate.
#
# This is a security contract. The rules are evaluated twice, independently: by the policy engine
# when it places a request in a tier, and again by the lowest actuation layer just before a frame
# leaves for Home Assistant. Both call `NeverRules.match` on the same object, which is why the
# rule data and its matching logic live here, below both of them.
#
# Rules are keyed by what survives a rename: domain, device class, label, integration platform and
# unique id. An entity id is never a key, because the owner can change it in the user interface.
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

None of them appears in `HouseService`, so they are unrepresentable rather than merely refused; a
test asserts the two sets stay disjoint. Widening `HouseService` into one of these is a contract
break. `zha`, `matter`, `zwave_js` and `mqtt` are here because their services pair new devices
or publish arbitrary messages.
"""


@dataclass(frozen=True, slots=True)
class NeverRule:
    """One entry of the NEVER list. An entity matches when EVERY given criterion holds.

    Attributes:
        rule_id: Stable name, shown in audit records and in `policy_explain`.
        domain: Entity domain (`lock`).
        device_classes: Any of these device classes (`garage`, `door`, `gate`).
        unclassified: With `device_classes`: ALSO match an entity that has no device class at
            all. A device class comes from a state attribute or an owner override and can be
            missing, so a rule that protects by device class must fail closed without one.
        label: This label is among the entity's effective labels.
        platform: Integration platform; with `unique_id` it pins one entity through renames.
        unique_id: Requires `platform`.

    Raises:
        InvalidValueError: No criterion at all, or a unique id without its platform.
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

House-specific entries (an intercom's door release, say) are added in policy.yaml by domain,
platform and unique id, because no built-in rule can know them.

`builtin.entry_cover` fails closed: a cover with NO device class is treated as a way into the
house until the owner gives it one in Home Assistant (`blind`, `shade`, `curtain`, ...).
"""


@dataclass(frozen=True, slots=True)
class NeverRules:
    """The complete NEVER list: the built-in rules followed by the policy document's additions.

    Build it with `NeverRules.with_additions`; the plain constructor exists for tests of the
    matching logic and does not add the built-in rules.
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
"""The reversible, bounded-harm services a key alone may ever reach.

Every other member of `HouseService` needs a witness at the least. `script.turn_on` joins this set
only for a routine the policy document marks `key_alone`. Not configurable: widening it is a code
change with a review of the generated reach list.
"""

CLAMPED_KEY_ALONE_SERVICES = frozenset({_S.MEDIA_VOLUME_SET, _S.CLIMATE_SET_TEMPERATURE})
"""Key-alone services whose number is only bounded by a clamp of policy.yaml.

With NO applicable clamp such a call needs a witness: an empty policy file must not let a stolen
key set the heating to its maximum. Brightness is not listed; it is 0 to 100 by nature.
"""

WITNESS_LABEL = LabelId("haso_witness")
"""Entities carrying this label always need a witness, whatever their domain or area."""


@dataclass(frozen=True, slots=True)
class NumericClamp:
    """Bounds for a numeric value, applied server-side before anything is approved.

    Attributes:
        clamp_id: Stable name, reported in `detail` when it changes a value.
        kind: The action whose value is bounded (`set_temperature`, `set_volume`, ...).
        minimum: Lowest value ever sent. Like the other bounds it is in the unit of the ACTION's
            value (percent for volume, the house's temperature unit), not of the service data.
        maximum: Highest value sent when the person did not say the number themselves.
        stated_maximum: Highest value sent when the turn transcript contains the number, which
            the SERVER checks; None means `maximum` applies regardless.
        entity: Restrict the clamp to one entity; None applies it to every target of `kind`.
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


@dataclass(frozen=True, slots=True)
class Routine:
    """A named whole-house routine: one audited script.

    Attributes:
        routine_id: The value of the `routine` argument of `run_routine`.
        script: The script entity, by rename-proof reference.
        say: What a voice client says once it has run.
        key_alone: True only for a routine that is safe with no witness (it only turns things
            off). The default is the WITNESS tier.
    """

    routine_id: RoutineId
    script: EntityRef
    say: str
    key_alone: bool = False


@dataclass(frozen=True, slots=True)
class SoftConfirmPolicy:
    """When a KEY_ALONE action still asks the client for a soft confirmation."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    """The parsed content of policy.yaml.

    Attributes:
        serial: Increases with every edit; reported by `node_hello` and part of every policy hash.
        never: Additions to the built-in NEVER list. The built-in list cannot be shortened.
        clamps: Numeric bounds.
        routines: The routines `run_routine` offers.
        audited_scenes: Scenes reviewed by the owner; any other scene is out of scope.
        soft_confirm: Soft confirmation triggers.
        challenge_ttl_s: Seconds a person has to confirm; at most `MAX_CHALLENGE_TTL_S`.
    """

    serial: int
    never: tuple[NeverRule, ...] = ()
    clamps: tuple[NumericClamp, ...] = ()
    routines: tuple[Routine, ...] = ()
    audited_scenes: frozenset[EntityRef] = frozenset()
    soft_confirm: SoftConfirmPolicy = field(default_factory=SoftConfirmPolicy)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S

    def __post_init__(self) -> None:
        if not 0 < self.challenge_ttl_s <= MAX_CHALLENGE_TTL_S:
            raise InvalidValueError(f"challenge_ttl_s must be in (0, {MAX_CHALLENGE_TTL_S}]")

    def routine(self, routine_id: RoutineId) -> Routine | None:
        """Return the routine with this id, or None when the document declares none."""
        return next((r for r in self.routines if r.routine_id == routine_id), None)


@dataclass(frozen=True, slots=True)
class AuditedTargets:
    """The scripts and scenes the owner has reviewed: the only ones that can ever be turned on.

    A script or a scene can do anything, including what the NEVER list forbids, so both
    enforcement layers hold this list: the policy engine, and the actuation facade, which checks
    it again just before a frame leaves. The composition root builds ONE object from the policy
    document and hands it to both.

    Attributes:
        scripts: The scripts of the declared routines.
        scenes: The audited scenes.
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
