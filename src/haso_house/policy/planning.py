"""What ONE target of an `EntityAction` would be sent, and what bounds the key alone on it.

The engine's step 7 and the planning half of step 4, per target: a number is brought inside the
owner's clamp BEFORE the service table reads it. A `set_light` is planned part by part, for what
the light can take (`parts_taken`): its brightness under a `set_brightness` clamp, its colour
temperature under a `set_color_temp` clamp, its colour only where policy.yaml opens colours to the
key alone. Pure: no I/O, no clock, no telemetry.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from haso_house.domain import (
    CLAMPED_BY,
    CLAMPED_KEY_ALONE_SERVICES,
    ActionKind,
    ClampKind,
    Entity,
    EntityAction,
    HouseService,
    HouseSnapshot,
    LightLook,
    LookPart,
    NumericClamp,
    PolicyDocument,
    ValueAdjustment,
    VerdictRule,
    clamp_for,
    parts_taken,
)
from haso_house.policy.rules import apply_clamp
from haso_house.service_table import PlannedService, plan_look, plan_service

_MODES = "supported_color_modes"
"""The state attribute in which Home Assistant says how a light can be lit."""


@dataclass(frozen=True, slots=True)
class TargetPlan:
    """One target's planned call, with what the engine's later steps read of it.

    Attributes:
        planned: None when the service table has nothing for it: the request is refused.
        adjustment: What a clamp changed of a number this target is sent.
        clamp: The clamp the verdict names: of the colour temperature sent, else of the number.
        unbounded: Why the key alone is not enough for what is sent: `no_clamp` for a number no
            clamp bounds where one must, `witness_color` for a colour policy.yaml did not open.
        left_out: The parts of a look this light cannot take, and is not sent.
    """

    planned: PlannedService | None
    adjustment: ValueAdjustment | None = None
    clamp: NumericClamp | None = None
    unbounded: VerdictRule | None = None
    left_out: frozenset[LookPart] = frozenset()


def plan_target(
    work: EntityAction,
    entity: Entity,
    snapshot: HouseSnapshot,
    document: PolicyDocument,
    transcript: str,
) -> TargetPlan:
    """Plan what `entity` would be sent for `work`, clamped, and say what bounds it.

    `transcript` is the turn's own words: a clamp's `stated_max` holds when the person said the
    number there.
    """
    if work.kind is ActionKind.SET_LIGHT:
        return _plan_look(work.look, entity, snapshot, document, transcript)
    kind = CLAMPED_BY.get(work.kind)
    clamp = None if kind is None else clamp_for(kind, entity, document.clamps)
    value, adjustment = work.value, None
    if clamp is not None and isinstance(value, int | float):
        value, adjustment = apply_clamp(value, clamp, transcript)
    planned = plan_service(work.kind, entity.domain, value, work.unit)
    # NO CLAMP, NO KEY-ALONE: an empty policy file must not let a stolen key set 35 degrees.
    unclamped = planned is not None and planned.service in CLAMPED_KEY_ALONE_SERVICES
    unbounded = VerdictRule.NO_CLAMP if unclamped and clamp is None else None
    return TargetPlan(planned, adjustment, clamp, unbounded)


def _plan_look(
    look: LightLook | None,
    entity: Entity,
    snapshot: HouseSnapshot,
    document: PolicyDocument,
    transcript: str,
) -> TargetPlan:
    """Plan a `set_light` for ONE light: the parts it can take, each inside its clamp."""
    if look is None or entity.domain != HouseService.LIGHT_TURN_ON.domain:
        return TargetPlan(None)
    state = snapshot.state(entity.entity_id)
    takes = parts_taken(None if state is None else state.attributes.get(_MODES))
    sent, left_out = look.sent_and_left_out(takes)
    dimmer = clamp_for(ClampKind.SET_BRIGHTNESS, entity, document.clamps)
    warmth = clamp_for(ClampKind.SET_COLOR_TEMP, entity, document.clamps)
    # Every number is clamped, sent or not: the service table holds the whole look to its fields.
    brightness, dimmed = _clamped(look.brightness, dimmer, transcript)
    color_temp, warmed = _clamped(look.color_temp, warmth, transcript)
    planned = plan_look(replace(look, brightness=brightness, color_temp=color_temp), sent)
    unbounded = None
    if LookPart.COLOR_TEMP in sent and warmth is None:
        # NO CLAMP, NO KEY-ALONE, for a white as for a set-point.
        unbounded = VerdictRule.NO_CLAMP
    elif LookPart.COLOR in sent and not document.colors_key_alone:
        # A colour can be a signal (a lamp that turns red for the door): opened by the owner only.
        unbounded = VerdictRule.WITNESS_COLOR
    if LookPart.COLOR_TEMP in sent:
        return TargetPlan(planned, warmed or _only(dimmed, sent), warmth, unbounded, left_out)
    clamp = dimmer if LookPart.BRIGHTNESS in sent else None
    return TargetPlan(planned, _only(dimmed, sent), clamp, unbounded, left_out)


def _clamped(
    value: float | None, clamp: NumericClamp | None, transcript: str
) -> tuple[float | None, ValueAdjustment | None]:
    """`value` inside `clamp`, and what changed; both untouched when there is no value or clamp."""
    if value is None or clamp is None:
        return value, None
    return apply_clamp(value, clamp, transcript)


def _only(dimmed: ValueAdjustment | None, sent: frozenset[LookPart]) -> ValueAdjustment | None:
    """A brightness that was changed, reported only for a light that is sent a brightness."""
    return dimmed if LookPart.BRIGHTNESS in sent else None
