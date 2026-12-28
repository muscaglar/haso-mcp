"""What a client's own `confirm` and `routines` do to a decision: both only ever narrow it.

docs/CONTRACTS.md section 7. `confirm` adds a soft confirmation and lowers nothing; a routine
outside `routines` is refused before anything else is looked at, with `out_of_scope` as the true
reason. A client with neither key is decided exactly as before they existed.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    Client,
    ClientConfirm,
    ConfirmationKind,
    DecisionOutcome,
    EntityRef,
    PolicyDocument,
    ReasonCode,
    Routine,
    RoutineId,
    SceneId,
    SceneRun,
    Tier,
    WitnessScope,
    house_known_to,
)
from haso_house.testing import (
    GOODNIGHT_SCRIPT,
    Elm,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
)
from tests.policy_engine.bench import (
    Bench,
    approved,
    asked,
    button_press,
    propose,
    refused,
    routine,
    soft_yes,
    unattended,
)

GOODNIGHT = RoutineId("goodnight")
WELCOME = RoutineId("welcome_home")
NO_ROUTINE = frozenset[RoutineId]()
LAMP_OFF = (ActionKind.TURN_OFF, Elm.lounge_lamp)


def asks_first(confirm: ClientConfirm, client: Client | None = None) -> Client:
    return replace(client or lounge_node(), confirm=confirm)


def only(*routines: RoutineId, client: Client | None = None) -> Client:
    return replace(client or lounge_node(), routines=frozenset(routines))


# ------------------------------------------------------------------------------ confirm


def test_a_client_without_a_confirm_is_asked_nothing_after_a_wake_word() -> None:
    bench = Bench.build()

    approved(bench.evaluate(propose(lounge_node(), bench.act(*LAMP_OFF))))
    approved(bench.evaluate(propose(lounge_node(), routine("goodnight"))))


@pytest.mark.parametrize("confirm", ClientConfirm)
def test_either_word_has_every_routine_asked_about_first(confirm: ClientConfirm) -> None:
    bench = Bench.build()
    proposal = propose(asks_first(confirm), routine("goodnight"))

    question = asked(bench.evaluate(proposal))
    yes = approved(bench.evaluate(proposal, soft_yes()))

    assert (question.kind, question.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
    assert question.prompt == "Shall I run goodnight?"
    assert yes.action.tier is Tier.KEY_ALONE


def test_the_word_routines_leaves_everything_else_as_it_was() -> None:
    bench = Bench.build()

    approved(
        bench.evaluate(propose(asks_first(ClientConfirm.ROUTINES), bench.act(*LAMP_OFF))),
    )


def test_the_word_always_has_an_action_and_a_scene_asked_about_too() -> None:
    bench, client = Bench.build(), asks_first(ClientConfirm.ALWAYS)
    scene = SceneRun(SceneId("date-night"), (bench.act(*LAMP_OFF),))

    for work in (bench.act(*LAMP_OFF), scene):
        question = asked(bench.evaluate(propose(client, work)))

        assert (question.kind, question.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
        approved(bench.evaluate(propose(client, work), soft_yes()))


def test_when_the_turn_would_be_asked_about_anyway_it_is_still_one_question() -> None:
    bench, client = Bench.build(), asks_first(ClientConfirm.ALWAYS)
    plain = propose(client, bench.act(*LAMP_OFF))

    over_media = replace(plain, claims=unattended(media_playing=True))

    assert asked(bench.evaluate(over_media)) == asked(bench.evaluate(plain))
    approved(bench.evaluate(over_media, soft_yes()))


def test_a_press_that_is_owed_is_still_owed_and_a_yes_does_not_stand_in_for_it() -> None:
    bench = Bench.build()
    proposal = propose(
        asks_first(ClientConfirm.ALWAYS, kitchen_node()),
        bench.act(ActionKind.OPEN, Elm.lounge_blind),
    )

    press = asked(bench.evaluate(proposal))
    yes = refused(bench.evaluate(proposal, soft_yes()))

    assert (press.kind, press.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert yes.reason is ReasonCode.CHALLENGE_MISMATCH
    approved(bench.evaluate(proposal, button_press()))


def test_what_is_refused_is_refused_and_not_asked_about() -> None:
    bench, client = Bench.build(), asks_first(ClientConfirm.ALWAYS)

    foreign = refused(
        bench.evaluate(propose(client, bench.act(ActionKind.TURN_OFF, "light.study_desk")))
    )
    tainted = refused(
        bench.evaluate(propose(client, bench.act(*LAMP_OFF), session_tainted=True)),
    )

    assert foreign.reason is ReasonCode.OUT_OF_SCOPE
    assert tainted.reason is ReasonCode.TAINTED_SESSION


def test_policy_explain_says_that_the_client_is_asked_first() -> None:
    bench = Bench.build()

    explained = bench.engine.explain(
        propose(asks_first(ClientConfirm.ALWAYS), bench.act(*LAMP_OFF)), bench.snapshot
    )

    assert explained.outcome is DecisionOutcome.NEEDS_CONFIRMATION
    assert explained.confirmation is ConfirmationKind.SOFT


# ------------------------------------------------------------------------------ routines


def test_a_client_runs_the_routines_of_its_list_in_the_tier_policy_gives_them() -> None:
    bench = Bench.build()
    client = only(GOODNIGHT, WELCOME, client=kitchen_node())

    approved(bench.evaluate(propose(client, routine("goodnight"))))
    press = asked(bench.evaluate(propose(client, routine("welcome_home"))))

    assert press.tier is Tier.WITNESS, "a list lowers nothing"


@pytest.mark.parametrize("listed", [NO_ROUTINE, frozenset({WELCOME})], ids=["none", "another"])
def test_a_routine_outside_the_list_is_out_of_scope_and_nothing_confirms_it(
    listed: frozenset[RoutineId],
) -> None:
    bench = Bench.build()
    proposal = propose(only(*listed), routine("goodnight"))
    tainted = replace(proposal, session_tainted=True)

    plain = refused(bench.evaluate(proposal))

    assert (plain.reason, plain.tier, plain.counted) == (ReasonCode.OUT_OF_SCOPE, None, 0)
    assert refused(bench.evaluate(proposal, soft_yes())) == plain
    assert refused(bench.evaluate(proposal, button_press("lounge-node"))) == plain
    assert refused(bench.evaluate(tainted)) == plain, "as a name nobody declared, taint or not"


def test_a_witness_routine_outside_the_list_is_out_of_scope_before_a_press_is_asked_for() -> None:
    bench = Bench.build()

    decision = bench.evaluate(
        propose(only(GOODNIGHT, client=kitchen_node()), routine("welcome_home"))
    )

    assert refused(decision).reason is ReasonCode.OUT_OF_SCOPE


def test_a_name_nobody_declared_is_unknown_with_a_list_and_without_one() -> None:
    bench = Bench.build()

    for client in (lounge_node(), only(GOODNIGHT), only()):
        decision = refused(bench.evaluate(propose(client, routine("self_destruct"))))

        assert (decision.reason, decision.counted) == (ReasonCode.UNKNOWN_ROUTINE, 0)


def test_policy_explain_tells_a_routine_the_client_has_not_got_from_one_nobody_has() -> None:
    bench = Bench.build()

    withheld = bench.engine.explain(propose(only(), routine("goodnight")), bench.snapshot)
    unknown = bench.engine.explain(propose(only(), routine("self_destruct")), bench.snapshot)

    assert withheld.reason is ReasonCode.OUT_OF_SCOPE
    assert unknown.reason is ReasonCode.UNKNOWN_ROUTINE


# --------------------------------------------- the script of a routine, as an entity of a room

IN_THE_LOUNGE = make_entity(
    "script.lights_out", area="lounge", platform="script", unique_id="elm-lights-out"
)


def lights_out(*ids: str) -> PolicyDocument:
    """Elm Cottage with a routine per id, all of them the one script that is in the lounge."""
    policy = elm_policy()
    more = tuple(Routine(RoutineId(each), IN_THE_LOUNGE.ref, "Done.", True) for each in ids)
    return replace(policy, routines=policy.routines + more)


def test_the_script_of_a_routine_outside_the_list_is_out_of_reach_even_at_home() -> None:
    bench = Bench.build(lights_out("lights_out"), extra=(IN_THE_LOUNGE,))
    on_it = bench.act(ActionKind.TURN_ON, IN_THE_LOUNGE.entity_id, named=True)

    def seen(client: Client) -> bool:
        return bool(bench.engine.readable(client, (IN_THE_LOUNGE,), bench.snapshot))

    assert seen(lounge_node())
    assert seen(only(RoutineId("lights_out")))
    assert not seen(only(GOODNIGHT))
    assert not seen(only())
    withheld = refused(bench.evaluate(propose(only(), on_it)))
    assert withheld.reason is ReasonCode.OUT_OF_SCOPE, "as an entity that does not exist"


def test_a_script_two_routines_share_is_in_reach_while_one_of_them_is() -> None:
    bench = Bench.build(lights_out("lights_out", "early_night"), extra=(IN_THE_LOUNGE,))
    client = only(RoutineId("early_night"))

    assert bench.engine.readable(client, (IN_THE_LOUNGE,), bench.snapshot) == (IN_THE_LOUNGE,)


def test_only_a_client_with_a_list_is_told_of_another_house() -> None:
    policy, house = lights_out("lights_out"), Bench.build(extra=(IN_THE_LOUNGE,)).snapshot
    all_of_them = only(*(each.routine_id for each in policy.routines))

    assert house_known_to(lounge_node(), house, policy.routines) is house
    assert house_known_to(all_of_them, house, policy.routines) is house
    known = house_known_to(only(GOODNIGHT), house, policy.routines)
    assert house.entities.keys() - known.entities.keys() == {
        IN_THE_LOUNGE.entity_id,
        *(each.entity_id for each in house.entities.values() if each.ref in _others(policy)),
    }


def _others(policy: PolicyDocument) -> set[EntityRef]:
    return {each.script for each in policy.routines if each.routine_id != GOODNIGHT}


def test_a_script_no_routine_runs_is_an_entity_like_any_other() -> None:
    bench = Bench.build(extra=(IN_THE_LOUNGE,))

    assert bench.engine.readable(only(), (IN_THE_LOUNGE,), bench.snapshot) == (IN_THE_LOUNGE,)
    assert elm_policy().routines[0].script == GOODNIGHT_SCRIPT


# ------------------------------------------------------------------------------ both only narrow


@pytest.mark.parametrize("confirm", [None, *ClientConfirm])
@pytest.mark.parametrize("listed", [None, NO_ROUTINE, frozenset({GOODNIGHT})])
@pytest.mark.parametrize("reach", ["key alone", "witness"])
def test_no_combination_ever_allows_what_the_client_could_not_do_without_it(
    confirm: ClientConfirm | None, listed: frozenset[RoutineId] | None, reach: str
) -> None:
    bench = Bench.build()
    before = kitchen_node() if reach == "witness" else lounge_node()
    before = replace(before, witness_scope=WitnessScope(all_areas=True))
    after = replace(before, confirm=confirm, routines=listed)
    works = [
        *(
            bench.act(ActionKind.TURN_OFF, each)
            for each in ("light.lounge_lamp", "light.study_desk")
        ),
        bench.act(ActionKind.OPEN, Elm.lounge_blind),
        *(routine(each.routine_id) for each in elm_policy().routines),
        routine("self_destruct"),
    ]
    strictness = [
        DecisionOutcome.APPROVED,
        DecisionOutcome.NEEDS_CONFIRMATION,
        DecisionOutcome.REFUSED,
    ]

    for work in works:
        was = bench.engine.explain(propose(before, work), bench.snapshot)
        now = bench.engine.explain(propose(after, work), bench.snapshot)

        assert strictness.index(now.outcome) >= strictness.index(was.outcome)
        if was.confirmation is ConfirmationKind.WITNESS:
            assert now.confirmation is not ConfirmationKind.SOFT
