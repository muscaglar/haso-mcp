"""The policy document: the owner's rules, as data.

`policy.yaml` is parsed into these types once at start-up (docs/CONTRACTS.md has the file schema).
They hold rule DATA only; the decisions belong to the policy engine. The NEVER rules a document
may add are defined in `haso_house.domain.never`, next to the built-in list they extend.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId, RoutineId
from haso_house.domain.never import NeverRule
from haso_house.domain.services import HouseService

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
