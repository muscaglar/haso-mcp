"""Scenes and scripts can do anything, so only the ones the owner reviewed can ever be turned on.

A scene must be audited, and still set what was reviewed; a script is reachable ONLY as the script
of a declared routine, through `run_routine`, and is WITNESS unless the owner marked the routine
key-alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import pytest

from haso_house.domain import (
    WITNESS_LABEL,
    ActionKind,
    Approved,
    AuditedTargets,
    ConfirmationKind,
    Entity,
    EntityId,
    EntityState,
    EntryPoint,
    HouseService,
    JsonValue,
    NeverRule,
    PolicyDocument,
    ReasonCode,
    Routine,
    RoutineId,
    Tier,
    VerdictRule,
)
from haso_house.testing import (
    GOODNIGHT_SCRIPT,
    HALLWAY_CEILING,
    KITCHEN_COOKING_SCENE,
    Elm,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
    make_state,
    voice_client,
)
from tests.policy_engine.bench import (
    Bench,
    approved,
    asked,
    button_press,
    light_group,
    propose,
    refused,
    routine,
)

K = ActionKind
KITCHEN_PARTY = make_entity("scene.kitchen_party", area="kitchen", platform="homeassistant")
KITCHEN_SCRIPT = make_entity(
    "script.kitchen_goodnight", area="kitchen", platform="script", unique_id="elm-goodnight"
)
"""The goodnight routine's own script, moved into the kitchen: declared, audited and in scope."""


def test_a_scene_the_owner_has_not_audited_is_out_of_scope() -> None:
    bench = Bench.build(extra=[KITCHEN_PARTY])
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, KITCHEN_PARTY.entity_id, named=True))

    decision = refused(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert (decision.reason, decision.blocked) == (ReasonCode.OUT_OF_SCOPE, ())
    assert (verdict.tier, verdict.rule) == (None, VerdictRule.UNAUDITED_SCENE)


COOKING = EntityId("scene.kitchen_cooking")
LIGHTS = frozenset({"light"})


def _with_the_scene_as(
    sets: list[JsonValue] | None,
    holds: frozenset[str] = LIGHTS,
    platform: str = "homeassistant",
    *,
    extra: Iterable[Entity] = (),
    groups: Iterable[tuple[Entity, EntityState]] = (),
) -> Bench:
    """Elm Cottage whose audited kitchen scene sets `sets` now; None: its state does not say."""
    ref = replace(KITCHEN_COOKING_SCENE, platform=platform)
    scene = make_entity(COOKING, area="kitchen", platform=platform, unique_id=ref.unique_id)
    attributes: dict[str, JsonValue] = {} if sets is None else {"entity_id": sets}
    state = replace(make_state(COOKING, "unknown"), attributes=attributes)
    policy = replace(elm_policy(), audited_scenes=frozenset({ref}), scenes_hold={ref: holds})
    more = list(groups) or [light_group("hall", Elm.hallway_ceiling, Elm.door_release)]
    return Bench.build(policy, without=[COOKING], extra=extra, groups=[(scene, state), *more])


@pytest.mark.parametrize(
    ("sets", "holds"),
    [
        ([Elm.kitchen_ceiling, "switch.voice_phones"], LIGHTS),
        ([Elm.front_door], LIGHTS),
        ([Elm.front_door], frozenset({"light", "lock"})),  # no file can say so; NEVER stands first
        ([Elm.door_release], LIGHTS),  # a light, and the owner's NEVER pin
        (["light.hall"], LIGHTS),  # the same pin, inside a group
        ([Elm.garage_door], frozenset({"light", "cover"})),
        ([7], LIGHTS),
        (None, LIGHTS),
    ],
)
def test_an_audited_scene_that_sets_more_than_was_reviewed_is_refused_and_says_so(
    sets: list[JsonValue] | None, holds: frozenset[str]
) -> None:
    bench = _with_the_scene_as(sets, holds)
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, COOKING, named=True))

    decision = refused(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert (decision.reason, decision.blocked) == (ReasonCode.OUT_OF_SCOPE, ())
    assert decision.say is not None and "has changed since" in decision.say
    assert (verdict.tier, verdict.rule) == (None, VerdictRule.SCENE_CHANGED)


@pytest.mark.parametrize(
    ("sets", "holds", "platform"),
    [
        ([Elm.kitchen_ceiling, Elm.lounge_lamp], LIGHTS, "homeassistant"),
        (["light.not_in_the_registry"], LIGHTS, "homeassistant"),
        ([Elm.kitchen_ceiling, Elm.lounge_blind], frozenset({"light", "cover"}), "homeassistant"),
        (None, LIGHTS, "hue"),  # a bridge keeps its scenes to itself, and its own lights
    ],
)
def test_an_audited_scene_that_sets_what_was_reviewed_runs_on_the_key_alone(
    sets: list[JsonValue] | None, holds: frozenset[str], platform: str
) -> None:
    bench = _with_the_scene_as(sets, holds, platform)

    decision = approved(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, COOKING))))

    assert decision.action.tier is Tier.KEY_ALONE


NIGHTLIGHT = make_entity("light.nightlight", labels=(WITNESS_LABEL,))
"""A light that every action on it asks the button for, wherever it is."""


@pytest.mark.parametrize(
    "sets",
    [
        [Elm.kitchen_ceiling, "light.nightlight"],
        ["light.hall", "light.not_in_the_registry"],
        ["light.house"],
    ],
    ids=["a light", "a member of a group", "a group of a group, and round again"],
)
def test_an_audited_scene_asks_for_the_press_that_a_light_it_sets_needs(
    sets: list[JsonValue],
) -> None:
    # The review was of a scene of lights. The owner said "never on the key alone" of the light.
    house = light_group("house", "light.hall", "light.house")
    hall = light_group("hall", Elm.hallway_ceiling, NIGHTLIGHT.entity_id)
    bench = _with_the_scene_as(sets, extra=[NIGHTLIGHT], groups=[house, hall])
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, COOKING))

    explained = bench.engine.explain(proposal, bench.snapshot)
    question = asked(bench.evaluate(proposal))
    pressed = approved(bench.evaluate(proposal, button_press()))
    lounge = voice_client("lounge-node", area="kitchen")  # the same reach, and no button

    assert (question.kind, question.entity_ids) == (ConfirmationKind.WITNESS, (COOKING,))
    assert (pressed.action.tier, pressed.action.entity_ids) == (Tier.WITNESS, (COOKING,))
    assert refused(bench.evaluate(propose(lounge, proposal.work))).reason is (
        ReasonCode.WITNESS_UNAVAILABLE
    )
    assert [(v.entity_id, v.rule) for v in explained.verdicts] == [
        (COOKING, VerdictRule.KEY_ALONE_AREA),
        (NIGHTLIGHT.entity_id, VerdictRule.WITNESS_LABEL),
    ]


def test_a_label_on_a_group_that_a_scene_sets_asks_for_the_press_too() -> None:
    group, state = light_group("hall", Elm.hallway_ceiling)
    labelled = replace(group, labels=frozenset({WITNESS_LABEL}))
    bench = _with_the_scene_as(["light.hall"], groups=[(labelled, state)])

    decision = asked(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, COOKING))))

    assert decision.kind is ConfirmationKind.WITNESS


def test_lights_and_an_audited_scene_run_on_the_key_alone_as_one_call_per_service() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, "scene.kitchen_cooking", Elm.kitchen_ceiling, "light.kitchen_table")

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    assert decision.action.tier is Tier.KEY_ALONE
    sent = {call.service: call.entity_ids for call in decision.action.calls}
    assert sent == {
        HouseService.LIGHT_TURN_ON: (Elm.kitchen_ceiling, "light.kitchen_table"),
        HouseService.SCENE_TURN_ON: ("scene.kitchen_cooking",),
    }


@pytest.mark.parametrize(
    ("kind", "tool"),
    # Every kind through `act`; the fast path builds the same `EntityAction`, so once is enough.
    [*((kind, EntryPoint.ACT) for kind in ActionKind), (K.TURN_ON, EntryPoint.HANDLE_UTTERANCE)],
)
def test_act_can_never_produce_a_script_call(kind: ActionKind, tool: EntryPoint) -> None:
    # Even a declared, audited script in the caller's own room: `act` has no row for a script.
    bench = Bench.build(without=[Elm.goodnight], extra=[KITCHEN_SCRIPT])
    work = bench.act(kind, KITCHEN_SCRIPT.entity_id, value=50.0)

    decision = refused(bench.evaluate(propose(kitchen_node(), work, tool=tool)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_routine_put_through_another_tool_is_refused() -> None:
    # `ApprovedAction` would raise for it; the engine has to refuse first.
    bench = Bench.build()

    for tool in (EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE):
        decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"), tool=tool)))
        assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_routine_marked_key_alone_runs_its_script_on_the_key_alone() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(propose(lounge_node(), routine("goodnight"))))

    (call,) = decision.action.calls
    assert (call.service, call.entity_ids) == (HouseService.SCRIPT_TURN_ON, (Elm.goodnight,))
    assert dict(call.data) == {}
    assert (decision.action.tier, decision.action.tool) == (Tier.KEY_ALONE, EntryPoint.RUN_ROUTINE)


def test_a_routine_is_witness_unless_the_owner_marked_it_key_alone() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), routine("welcome_home"))

    first = asked(bench.evaluate(proposal))
    second = approved(bench.evaluate(proposal, button_press()))
    no_pin = refused(bench.evaluate(propose(lounge_node(), routine("welcome_home"))))

    assert (first.kind, first.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert first.prompt == "Press the confirm button to run welcome home."  # never its script
    assert first.entity_ids == second.action.entity_ids == ("script.welcome_home",)
    assert second.action.tier is Tier.WITNESS
    assert no_pin.reason is ReasonCode.WITNESS_UNAVAILABLE


def test_a_routine_the_policy_does_not_declare_is_unknown() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("open_the_garage"))))

    assert (decision.reason, decision.tier, decision.blocked) == (
        ReasonCode.UNKNOWN_ROUTINE,
        None,
        (),
    )


def test_a_routine_whose_script_does_not_resolve_is_unknown() -> None:
    bench = Bench.build(without=[Elm.goodnight])

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert decision.reason is ReasonCode.UNKNOWN_ROUTINE


def test_a_routine_whose_reference_is_not_a_script_is_unknown_and_nothing_raises() -> None:
    # The file parser refuses such a routine, but the document type does not: the engine must
    # not try to turn a light on as a script (the call itself would refuse to be built).
    lamp = Routine(RoutineId("lamp"), HALLWAY_CEILING, "Done.", key_alone=True)
    bench = Bench.build(replace(elm_policy(), routines=(*elm_policy().routines, lamp)))
    proposal = propose(kitchen_node(), routine("lamp"))

    decision = refused(bench.evaluate(proposal))
    explanation = bench.engine.explain(proposal, bench.snapshot)

    assert decision.reason is explanation.reason is ReasonCode.UNKNOWN_ROUTINE
    assert [verdict.rule for verdict in explanation.verdicts] == [VerdictRule.UNDECLARED_SCRIPT]


def test_a_routine_whose_script_is_not_on_the_audited_list_is_unknown() -> None:
    # The document and the audited list are built from one file; if they ever disagree, the
    # stricter one wins, exactly as it does in the lowest actuation layer.
    nothing_audited = AuditedTargets(scripts=frozenset(), scenes=frozenset())
    bench = Bench.build(audited=nothing_audited)
    proposal = propose(kitchen_node(), routine("goodnight"))

    decision = refused(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert decision.reason is ReasonCode.UNKNOWN_ROUTINE
    assert verdict.rule is VerdictRule.UNDECLARED_SCRIPT


def test_a_routine_whose_script_matches_a_never_rule_is_never_tier() -> None:
    pin = NeverRule(
        "elm.no_goodnight",
        domain=GOODNIGHT_SCRIPT.domain,
        platform=GOODNIGHT_SCRIPT.platform,
        unique_id=GOODNIGHT_SCRIPT.unique_id,
    )
    bench = Bench.build(replace(elm_policy(), never=(*elm_policy().never, pin)))

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == ()  # a routine's script is not the caller's to know


def test_a_key_alone_routine_whose_script_is_labelled_for_a_witness_needs_one() -> None:
    labelled = make_entity(
        "script.goodnight",
        platform="script",
        unique_id=GOODNIGHT_SCRIPT.unique_id,
        labels=["haso_witness"],
    )
    bench = Bench.build(without=[Elm.goodnight], extra=[labelled])

    decision = asked(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)


def test_an_empty_policy_offers_no_routine_and_no_scene() -> None:
    bench = Bench.build(PolicyDocument(serial=1))
    client = kitchen_node()
    scene = propose(client, bench.act(K.TURN_ON, "scene.kitchen_cooking"))

    assert refused(bench.evaluate(propose(client, routine("goodnight")))).reason is (
        ReasonCode.UNKNOWN_ROUTINE
    )
    assert refused(bench.evaluate(scene)).reason is ReasonCode.OUT_OF_SCOPE
    assert not isinstance(bench.evaluate(scene), Approved)
