"""A light that SHOWS a switch ("Show as light") cuts that switch's power, and is judged for it.

Voice cannot move a switch. So whatever the owner said of the switch, a label or a pin under
`never`, has to hold for the light, which is the only one of the two that a client can ask for.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import ActionKind, NeverRule, ReasonCode, Tier
from haso_house.testing import elm_policy, kitchen_node, make_entity
from tests.policy_engine.bench import Bench, approved, propose, refused

PLUG = make_entity("switch.freezer_plug", platform="tplink", unique_id="elm-freezer")
LIGHT = replace(
    make_entity("light.freezer_plug", area="kitchen", platform="switch_as_x"), shows=PLUG
)
PIN = NeverRule("elm.freezer", domain="switch", platform="tplink", unique_id="elm-freezer")


def test_a_never_pin_of_the_switch_refuses_the_light() -> None:
    policy = elm_policy()
    pinned = Bench.build(replace(policy, never=(*policy.never, PIN)), extra=[PLUG, LIGHT])
    off = pinned.act(ActionKind.TURN_OFF, LIGHT.entity_id, named=True)

    decision = refused(pinned.evaluate(propose(kitchen_node(), off)))
    unpinned = Bench.build(extra=[PLUG, LIGHT]).evaluate(propose(kitchen_node(), off))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == (LIGHT.entity_id,)
    assert approved(unpinned).action.entity_ids == (LIGHT.entity_id,)
    assert not pinned.engine.readable(kitchen_node(), [LIGHT], pinned.snapshot)
