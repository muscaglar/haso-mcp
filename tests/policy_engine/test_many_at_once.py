"""Many things at once, from a speaker with no confirm button: asked about, not turned away.

Only the COUNT may be answered by a spoken yes, and only for a client that has no witness set up.
Whatever else asks for a witness (a label, a service, another room) never takes one, and is told
so in words a person can act on.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import pytest

from haso_house.domain import (
    DEFAULT_SAY,
    ActionKind,
    Client,
    ConfirmationKind,
    Decision,
    EntityId,
    EntityLimits,
    HouseService,
    ManyWithoutWitness,
    PolicyDocument,
    ReasonCode,
    Tier,
    TurnClaims,
)
from haso_house.testing import Elm, elm_policy, kitchen_node, lounge_node, make_entity
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    more_kitchen_lights,
    propose,
    refused,
    soft_yes,
    unattended,
)

K = ActionKind
SPOTS = more_kitchen_lights(40)
LIGHTS = (*KITCHEN_LIGHTS, *(spot.entity_id for spot in SPOTS))
ELEVEN = LIGHTS[:11]
ALARM_LIGHT = make_entity(
    "light.kitchen_alarm", area="kitchen", platform="hue", labels=("haso_witness",)
)
NO_BUTTON = replace(kitchen_node(), witness_pin=None)
"""A room speaker with no confirm button set up."""
NONE_SET_UP = "That one always needs a confirm button, and none is set up for this speaker."
CANNOT_SEE_IT = "That needs the confirm button, which I can't see now."


def policy(
    alone: int = 6, most: int = 12, many: ManyWithoutWitness = ManyWithoutWitness.ASK
) -> PolicyDocument:
    return replace(elm_policy(), limits=EntityLimits(alone, most, many))


REFUSING = policy(many=ManyWithoutWitness.REFUSE)


def furnished(document: PolicyDocument | None = None, *, without: Iterable[EntityId] = ()) -> Bench:
    return Bench.build(document, extra=(*SPOTS, ALARM_LIGHT), without=without)


def lights_off(
    bench: Bench,
    client: Client,
    *entity_ids: str,
    claims: TurnClaims | None = None,
    session_tainted: bool = False,
) -> Decision:
    work = bench.act(K.TURN_OFF, *entity_ids)
    return bench.evaluate(propose(client, work, claims=claims, session_tainted=session_tainted))


def test_eleven_lights_from_a_speaker_with_no_button_are_asked_about_with_the_number() -> None:
    bench = furnished()

    question = asked(lights_off(bench, NO_BUTTON, *ELEVEN))

    assert (question.kind, question.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
    assert question.prompt == "That's 11 things at once. Shall I go ahead?"
    assert question.entity_ids == tuple(sorted(ELEVEN))


def test_after_the_yes_it_runs_on_the_key_alone_every_light_once() -> None:
    bench = furnished()
    proposal = propose(NO_BUTTON, bench.act(K.TURN_OFF, *ELEVEN))
    question = asked(bench.evaluate(proposal))

    action = approved(bench.evaluate(proposal, soft_yes())).action

    assert (action.tier, action.policy_hash) == (Tier.KEY_ALONE, question.policy_hash)
    assert [(call.service, call.entity_ids) for call in action.calls] == [
        (HouseService.LIGHT_TURN_OFF, tuple(sorted(ELEVEN)))
    ]


def test_no_wake_word_and_many_at_once_is_still_one_question_and_it_says_the_number() -> None:
    bench = furnished()

    question = asked(lights_off(bench, NO_BUTTON, *ELEVEN, claims=unattended()))

    assert question.kind is ConfirmationKind.SOFT
    assert question.prompt == "That's 11 things at once. Shall I go ahead?"


def test_a_few_lights_are_asked_about_as_ever_only_when_nobody_said_the_wake_word() -> None:
    bench = furnished()

    assert approved(lights_off(bench, NO_BUTTON, *LIGHTS[:6])).action.tier is Tier.KEY_ALONE
    assert asked(lights_off(bench, NO_BUTTON, *LIGHTS[:6], claims=unattended())).prompt == (
        "Shall I go ahead?"
    )


def test_a_client_that_has_a_button_still_needs_the_press_and_no_yes_stands_in_for_it() -> None:
    bench = furnished()
    proposal = propose(kitchen_node(), bench.act(K.TURN_OFF, *ELEVEN))

    question = asked(bench.evaluate(proposal))

    assert (question.kind, question.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert question.prompt == "Press the confirm button to turn off 11 things in the Kitchen."
    assert refused(bench.evaluate(proposal, soft_yes())).reason is ReasonCode.CHALLENGE_MISMATCH


@pytest.mark.parametrize(
    ("alone", "most", "count", "answer"),
    [
        (6, 12, 7, ConfirmationKind.SOFT),
        (6, 12, 12, ConfirmationKind.SOFT),
        (6, 12, 13, ReasonCode.TOO_MANY_TARGETS),
        (16, 20, 16, None),  # within the key-alone cap: nothing to ask
        (16, 20, 17, ConfirmationKind.SOFT),
        (6, 64, 32, ConfirmationKind.SOFT),
        (6, 64, 33, ReasonCode.WITNESS_UNAVAILABLE),  # more than any key-alone approval holds
    ],
)
def test_the_question_is_asked_between_the_two_caps_and_nowhere_else(
    alone: int, most: int, count: int, answer: ConfirmationKind | ReasonCode | None
) -> None:
    bench = furnished(policy(alone, most))

    decision = lights_off(bench, NO_BUTTON, *LIGHTS[:count])

    if answer is None:
        assert len(approved(decision).action.entity_ids) == count
    elif isinstance(answer, ConfirmationKind):
        question = asked(decision)
        assert (question.kind, question.tier) == (answer, Tier.KEY_ALONE)
        assert question.entity_ids == tuple(sorted(LIGHTS[:count]))  # none was dropped
        assert question.prompt == f"That's {count} things at once. Shall I go ahead?"
    else:
        assert refused(decision).reason is answer


def test_a_clients_own_lower_cap_is_where_its_question_begins() -> None:
    bench = furnished()
    careful = replace(NO_BUTTON, key_alone=replace(NO_BUTTON.key_alone, max_entities=2))

    assert approved(lights_off(bench, careful, *LIGHTS[:2])).action.tier is Tier.KEY_ALONE
    assert asked(lights_off(bench, careful, *LIGHTS[:3])).prompt == (
        "That's 3 things at once. Shall I go ahead?"
    )


def test_with_refuse_the_answer_says_how_many_it_was_and_how_many_would_do() -> None:
    bench = furnished(REFUSING)
    careful = replace(NO_BUTTON, key_alone=replace(NO_BUTTON.key_alone, max_entities=4))

    refusal = refused(lights_off(bench, NO_BUTTON, *ELEVEN))
    lowered = refused(lights_off(bench, careful, *ELEVEN))

    assert (refusal.reason, refusal.tier, refusal.counted) == (
        ReasonCode.WITNESS_UNAVAILABLE,
        Tier.WITNESS,
        11,
    )
    assert refusal.say == "That's 11 things at once. From here I can do up to 6 at a time."
    assert lowered.say == "That's 11 things at once. From here I can do up to 4 at a time."
    said_yes = bench.evaluate(propose(NO_BUTTON, bench.act(K.TURN_OFF, *ELEVEN)), soft_yes())
    assert refused(said_yes).reason is ReasonCode.WITNESS_UNAVAILABLE  # a yes opens nothing here


def test_more_than_a_yes_can_open_is_told_how_many_a_yes_can() -> None:
    bench = furnished(policy(6, 64))

    refusal = refused(lights_off(bench, NO_BUTTON, *LIGHTS[:40]))

    assert refusal.say == "That's 40 things at once. From here I can do up to 32 at a time."


@pytest.mark.parametrize(
    "targets",
    [
        pytest.param((ALARM_LIGHT.entity_id,), id="one light labelled haso_witness"),
        pytest.param((*ELEVEN, ALARM_LIGHT.entity_id), id="many lights, one of them labelled"),
    ],
)
@pytest.mark.parametrize("document", [None, REFUSING], ids=["ask", "refuse"])
def test_a_label_never_takes_a_spoken_yes_and_says_that_no_button_is_set_up(
    targets: tuple[str, ...], document: PolicyDocument | None
) -> None:
    bench = furnished(document)
    proposal = propose(NO_BUTTON, bench.act(K.TURN_OFF, *targets))

    for decision in (bench.evaluate(proposal), bench.evaluate(proposal, soft_yes())):
        assert (refused(decision).reason, refused(decision).say) == (
            ReasonCode.WITNESS_UNAVAILABLE,
            NONE_SET_UP,
        )


def test_a_witness_tier_service_never_takes_a_spoken_yes_either() -> None:
    bench = furnished()
    proposal = propose(lounge_node(), bench.act(K.OPEN, Elm.lounge_blind))

    for decision in (bench.evaluate(proposal), bench.evaluate(proposal, soft_yes())):
        assert (refused(decision).reason, refused(decision).say) == (
            ReasonCode.WITNESS_UNAVAILABLE,
            NONE_SET_UP,
        )


def test_a_button_that_is_set_up_and_cannot_be_seen_keeps_the_sentence_it_had() -> None:
    bench = furnished(without=[Elm.kitchen_button])

    many = refused(lights_off(bench, kitchen_node(), *ELEVEN))
    labelled = refused(lights_off(bench, kitchen_node(), ALARM_LIGHT.entity_id))

    assert {many.reason, labelled.reason} == {ReasonCode.WITNESS_UNAVAILABLE}
    assert (many.say, labelled.say) == (None, None)  # the default: it fits, the button IS there
    assert DEFAULT_SAY[ReasonCode.WITNESS_UNAVAILABLE] == CANNOT_SEE_IT


def test_a_tainted_session_is_refused_before_anything_is_asked() -> None:
    bench = furnished()

    refusal = refused(lights_off(bench, NO_BUTTON, *ELEVEN, session_tainted=True))

    assert (refusal.reason, refusal.say) == (ReasonCode.TAINTED_SESSION, None)


def test_asking_or_refusing_is_part_of_the_policy_hash() -> None:
    def hashed(document: PolicyDocument) -> str:
        return approved(lights_off(furnished(document), NO_BUTTON, LIGHTS[0])).action.policy_hash

    assert hashed(policy()) == hashed(elm_policy())
    assert hashed(policy()) != hashed(REFUSING)
