"""What the label guide says that `critical_power` stops, held to what the policy engine does.

An owner labels the freezer's plug and goes by `examples/home-assistant/labels.md` from then on. So
each way past the label that the engine leaves open is played here first, and then the guide has to
name it: told that there is none, an owner lists the routine that cuts the power.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from haso_house.domain import CRITICAL_LABEL, ActionKind, JsonValue, ReasonCode, Tier, VerdictRule
from haso_house.testing import elm_policy, kitchen_node, lounge_node, make_entity, make_state
from tests.policy_engine.bench import Bench, approved, propose, refused, routine

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
GUIDE = REPO / "examples" / "home-assistant" / "labels.md"
WALKTHROUGH = REPO / "docs" / "walkthrough.html"

FREEZER = make_entity("light.kitchen_freezer", area="kitchen", labels=(CRITICAL_LABEL,))
"""The plug, shown as a light: of the room and of the domain that a reviewed scene may set."""
SCENE, ROOM_LIGHT = "scene.kitchen_cooking", "light.kitchen_zone"


def _kitchen(platform: str, *listed: str) -> Bench:
    """Elm Cottage with the plug, and an audited scene and a room light that list `listed`."""
    made = [make_entity(each, area="kitchen", platform=platform) for each in (SCENE, ROOM_LIGHT)]
    lists: dict[str, JsonValue] = {"entity_id": list(listed)} if listed else {}
    states = [replace(make_state(each.entity_id, "on"), attributes=lists) for each in made]
    policy = replace(elm_policy(), audited_scenes=frozenset({made[0].ref}))
    return Bench.build(
        policy,
        without=[made[0].entity_id],
        extra=[FREEZER],
        groups=zip(made, states, strict=True),
    )


def _said() -> str:
    return " ".join(GUIDE.read_text(encoding="utf-8").split())


def test_the_guide_says_what_critical_power_stops_and_names_each_way_past_it() -> None:
    node, on, off = kitchen_node(), ActionKind.TURN_ON, ActionKind.TURN_OFF
    house, bridge = _kitchen("homeassistant", FREEZER.entity_id), _kitchen("hue")
    zone = _kitchen("hue", FREEZER.entity_id)

    by_name = refused(house.evaluate(propose(node, house.act(off, FREEZER.entity_id))))
    listing = [
        each.engine.explain(propose(node, each.act(on, SCENE)), each.snapshot)
        for each in (house, zone)
    ]
    past = [
        bridge.evaluate(propose(node, bridge.act(on, SCENE))),  # lists nothing: nobody can tell
        house.evaluate(propose(node, routine("goodnight"))),  # nor what a script does
        zone.evaluate(propose(node, zone.act(off, ROOM_LIGHT))),  # one light, whatever it lists
    ]

    assert by_name.reason is ReasonCode.NEVER_TIER
    assert [each.verdicts[0].rule for each in listing] == [VerdictRule.SCENE_CHANGED] * 2
    assert [approved(decision).action.tier for decision in past] == [Tier.KEY_ALONE] * 3
    (row,) = [cell for cell in _said().split(" | ") if cell.startswith("**NEVER.** Refused")]
    assert "An audited scene that lists it is not run." in row
    assert "a routine, the speech script or such a scene that touches the plug" in row
    assert "a bridge's own ROOM or ZONE light is one light" in _said()
    assert "gets around it" not in _said()


def test_the_guide_counts_the_key_alone_routines_among_what_a_key_moves_alone() -> None:
    house = Bench.build()  # where the script of `goodnight` has no area, so no scope covers it

    decision = approved(house.evaluate(propose(lounge_node(), routine("goodnight"))))

    assert decision.action.tier is Tier.KEY_ALONE
    assert "its `key_alone` scope and the key-alone routines" in _said()


def test_the_walkthrough_says_beside_the_never_list_what_the_server_cannot_see() -> None:
    page = " ".join(WALKTHROUGH.read_text(encoding="utf-8").split())

    (_, tile) = page.split('<span class="pill pill--stop">never</span><p>')

    never = tile.partition("</p>")[0]
    assert "anything labelled <code>critical_power</code>" in never
    assert "It does not look inside a script" in never, "or an owner lists one without reading it"
    assert "a scene that does not say what it sets" in never
