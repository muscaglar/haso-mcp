"""An agent scene's run, judged by the real engine: each light as `act` would be, nothing trimmed.

The strictest part decides the tier, any part out of reach or on the NEVER list refuses the whole
run, and the calls are what each light can take of its own look, inside the clamps.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import (
    ActionKind,
    EntityAction,
    EntityId,
    EntityLimits,
    EntryPoint,
    HouseService,
    LightLook,
    ReasonCode,
    SceneId,
    SceneRun,
    Tier,
    VerdictRule,
)
from haso_house.testing import elm_policy, kitchen_node, lounge_node
from tests.policy_engine.bench import Bench, approved, asked, light_group, propose, refused

SCENE = SceneId("sc-1")


def part(
    bench: Bench, entity_id: str, kind: ActionKind, look: LightLook | None = None
) -> EntityAction:
    return EntityAction(kind, bench.entities(entity_id), look=look)


def date_night(bench: Bench) -> SceneRun:
    """The lounge as it was kept: the lamp a dim orange, the ceiling half up, the shelf off."""
    return SceneRun(
        SCENE,
        (
            part(
                bench,
                "light.lounge_lamp",
                ActionKind.SET_LIGHT,
                LightLook(30.0, color=(255, 140, 0)),
            ),
            part(bench, "light.lounge_ceiling", ActionKind.SET_LIGHT, LightLook(50.0)),
            part(bench, "light.lounge_shelf", ActionKind.TURN_OFF),
        ),
    )


def test_each_light_is_sent_its_own_look_on_the_key_alone() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(lounge_node(), date_night(bench), tool=EntryPoint.RUN_SCENE))
    )

    calls = {(call.service, *call.entity_ids): dict(call.data) for call in decision.action.calls}
    assert decision.action.tier is Tier.KEY_ALONE
    assert calls == {
        (HouseService.LIGHT_TURN_ON, EntityId("light.lounge_lamp")): {
            "brightness_pct": 30.0,
            "rgb_color": (255, 140, 0),
        },
        (HouseService.LIGHT_TURN_ON, EntityId("light.lounge_ceiling")): {"brightness_pct": 50.0},
        (HouseService.LIGHT_TURN_OFF, EntityId("light.lounge_shelf")): {},
    }


def test_from_a_room_whose_witness_scope_holds_the_lights_the_scene_needs_the_button() -> None:
    bench = Bench.build()

    decision = asked(
        bench.evaluate(propose(kitchen_node(), date_night(bench), tool=EntryPoint.RUN_SCENE))
    )

    assert decision.tier is Tier.WITNESS
    assert decision.prompt == "Press the confirm button to set 3 things in the Lounge."


def test_a_light_out_of_reach_refuses_the_whole_scene_as_absent() -> None:
    bench = Bench.build()
    run = SceneRun(
        SCENE,
        (
            part(bench, "light.lounge_lamp", ActionKind.TURN_ON),
            part(bench, "light.kitchen_ceiling", ActionKind.TURN_ON),
        ),
    )

    decision = refused(bench.evaluate(propose(lounge_node(), run, tool=EntryPoint.RUN_SCENE)))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


def test_a_never_light_refuses_the_scene_and_is_named_to_nobody() -> None:
    bench = Bench.build()
    run = SceneRun(
        SCENE,
        (
            part(bench, "light.hallway_ceiling", ActionKind.TURN_ON),
            part(bench, "light.front_door_release", ActionKind.TURN_ON),
        ),
    )

    decision = refused(bench.evaluate(propose(kitchen_node(), run, tool=EntryPoint.RUN_SCENE)))

    assert (decision.reason, decision.blocked) == (ReasonCode.NEVER_TIER, ())


def test_a_colour_policy_does_not_open_puts_the_scene_behind_the_button() -> None:
    bench = Bench.build(replace(elm_policy(), colors_key_alone=False))

    explained = bench.engine.explain(
        propose(kitchen_node(), _kitchen_colour(bench)), bench.snapshot
    )

    rules = {verdict.entity_id: verdict.rule for verdict in explained.verdicts}
    assert explained.tier is Tier.WITNESS
    assert rules[EntityId("light.kitchen_table")] is VerdictRule.WITNESS_COLOR
    assert rules[EntityId("light.kitchen_ceiling")] is VerdictRule.KEY_ALONE_AREA


def _kitchen_colour(bench: Bench) -> SceneRun:
    return SceneRun(
        SCENE,
        (
            part(bench, "light.kitchen_table", ActionKind.SET_LIGHT, LightLook(color=(255, 0, 0))),
            part(bench, "light.kitchen_ceiling", ActionKind.TURN_OFF),
        ),
    )


def test_a_white_is_brought_inside_its_clamp_at_the_run_as_well() -> None:
    bench = Bench.build()
    run = SceneRun(
        SCENE,
        (part(bench, "light.lounge_lamp", ActionKind.SET_LIGHT, LightLook(color_temp=9000.0)),),
    )

    decision = approved(bench.evaluate(propose(lounge_node(), run, tool=EntryPoint.RUN_SCENE)))

    (call,) = decision.action.calls
    assert dict(call.data) == {"color_temp_kelvin": 6500}


def test_a_group_in_a_scenes_place_stands_for_lights_no_part_sets_and_is_refused() -> None:
    group, listed = light_group(
        "lounge_all", "light.lounge_lamp", "light.lounge_ceiling", area="lounge"
    )
    bench = Bench.build(groups=[(group, listed)])
    run = SceneRun(SCENE, (EntityAction(ActionKind.TURN_ON, (group,)),))

    decision = refused(bench.evaluate(propose(lounge_node(), run, tool=EntryPoint.RUN_SCENE)))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


def test_more_lights_than_the_key_moves_alone_ask_as_any_call_does() -> None:
    bench = Bench.build(replace(elm_policy(), limits=EntityLimits(2, 12)))

    decision = asked(
        bench.evaluate(propose(lounge_node(), date_night(bench), tool=EntryPoint.RUN_SCENE))
    )

    assert decision.prompt == "That's 3 things at once. Shall I go ahead?"
