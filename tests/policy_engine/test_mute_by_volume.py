"""A mute of a media player that cannot mute: a volume of 0, decided exactly as `set_volume` is.

Home Assistant's Apple TV integration, for one, never says VOLUME_MUTE. Elm Cottage's lounge
speaker is such a player. Its kitchen speaker can mute, and its lounge TV, which says no feature
at all, is sent `volume_mute` as before. What the server remembers of the volume before a mute
reaches the engine in the proposal (`volumes_before_mute`); the memory itself is tested in
tests/usecases_actuation/test_muting.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    ClampKind,
    Client,
    ConfirmationKind,
    Decision,
    DecisionOutcome,
    EntityId,
    HouseService,
    JsonValue,
    NumericClamp,
    PolicyDocument,
    ProposedAction,
    ReasonCode,
    Tier,
    ValueAdjustment,
    VerdictRule,
)
from haso_house.testing import (
    Elm,
    clean_claims,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
)
from tests.policy_engine.bench import Bench, approved, asked, propose, refused

K = ActionKind
SPEAKER = Elm.lounge_speaker
TV = EntityId("media_player.lounge_tv")
NO_CLAMPS = PolicyDocument(serial=1)
"""An empty policy file: no clamp bounds a volume."""

KITCHEN_AIRPLAY = make_entity(
    "media_player.kitchen_airplay", area="kitchen", platform="apple_tv", supported_features=4
)
"""A player that cannot mute in the kitchen node's own room, which Elm Cottage does not have."""
AIRPLAY = KITCHEN_AIRPLAY.entity_id
LOUNGE_AIRPLAY = make_entity(
    "media_player.lounge_airplay", area="lounge", platform="apple_tv", supported_features=4
)
"""A second player that cannot mute in the lounge, beside the speaker."""

type Sent = dict[tuple[EntityId, ...], tuple[HouseService, dict[str, JsonValue]]]


def remembering(proposal: ProposedAction, volumes: Mapping[EntityId, float]) -> ProposedAction:
    """The proposal as the server makes it once it remembers `volumes`, in percent."""
    return replace(proposal, volumes_before_mute=volumes)


def sent(decision: Decision) -> Sent:
    """Each call of an approval: its targets, its service and its data."""
    calls = approved(decision).action.calls
    return {call.entity_ids: (call.service, dict(call.data)) for call in calls}


def volume(level: float) -> tuple[HouseService, dict[str, JsonValue]]:
    return HouseService.MEDIA_VOLUME_SET, {"volume_level": level}


def muted(flag: bool) -> tuple[HouseService, dict[str, JsonValue]]:
    return HouseService.MEDIA_VOLUME_MUTE, {"is_volume_muted": flag}


def test_a_mute_of_a_player_that_cannot_mute_is_a_volume_of_0_inside_the_clamp() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(propose(lounge_node(), bench.act(K.MUTE, SPEAKER))))

    assert sent(decision) == {(SPEAKER,): volume(0.0)}
    assert decision.action.tier is Tier.KEY_ALONE
    assert decision.adjustment is None  # 0 lies inside Elm's 0..40


def test_a_player_that_can_mute_is_still_muted_and_its_volume_left_alone() -> None:
    bench = Bench.build()
    speaker = Elm.kitchen_speaker

    mute = bench.evaluate(propose(kitchen_node(), bench.act(K.MUTE, speaker)))
    unmute = bench.evaluate(propose(kitchen_node(), bench.act(K.UNMUTE, speaker)))

    assert sent(mute) == {(speaker,): muted(True)}
    assert sent(unmute) == {(speaker,): muted(False)}


def test_an_unmute_sets_back_the_volume_the_server_remembers() -> None:
    bench = Bench.build()
    unmute = propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER))

    decision = approved(bench.evaluate(remembering(unmute, {SPEAKER: 25.0})))

    assert sent(decision) == {(SPEAKER,): volume(0.25)}
    assert decision.action.tier is Tier.KEY_ALONE


def test_an_unmute_with_no_volume_remembered_is_refused_with_words_that_ask_for_one() -> None:
    bench = Bench.build()
    unmute = propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER))
    of_another = remembering(unmute, {Elm.kitchen_speaker: 30.0})

    for proposal in (unmute, of_another):
        decision = refused(bench.evaluate(proposal))
        # No words of policy's own: the reason's sentence, "I don't know what volume it was at."
        assert (decision.reason, decision.tier, decision.say) == (
            ReasonCode.VOLUME_UNKNOWN,
            None,
            None,
        )
    (verdict,) = bench.engine.explain(unmute, bench.snapshot).verdicts
    assert (verdict.entity_id, verdict.tier, verdict.rule) == (
        SPEAKER,
        None,
        VerdictRule.VOLUME_UNKNOWN,
    )


def test_a_player_with_no_volume_known_is_left_out_and_the_rest_of_the_area_is_unmuted() -> None:
    # As a light that cannot take a colour is sent the rest: the TV is unmuted, the speaker named.
    bench = Bench.build()
    unmute = propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER, TV))

    decision = approved(bench.evaluate(unmute))

    assert sent(decision) == {(TV,): muted(False)}
    assert decision.action.entity_ids == (TV,)
    assert decision.volume_unknown == (SPEAKER,)
    explained = bench.engine.explain(unmute, bench.snapshot)
    assert (explained.outcome, explained.services) == (
        DecisionOutcome.APPROVED,
        (HouseService.MEDIA_VOLUME_MUTE,),
    )
    rules = {verdict.entity_id: (verdict.tier, verdict.rule) for verdict in explained.verdicts}
    assert rules[SPEAKER] == (None, VerdictRule.VOLUME_UNKNOWN)


def test_an_unmute_that_leaves_nothing_to_send_is_refused() -> None:
    bench = Bench.build(extra=[LOUNGE_AIRPLAY])
    unmute = propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER, LOUNGE_AIRPLAY.entity_id))

    decision = refused(bench.evaluate(unmute))
    one_known = approved(bench.evaluate(remembering(unmute, {SPEAKER: 25.0})))

    assert (decision.reason, decision.counted) == (ReasonCode.VOLUME_UNKNOWN, 2)
    assert sent(one_known) == {(SPEAKER,): volume(0.25)}
    assert one_known.volume_unknown == (LOUNGE_AIRPLAY.entity_id,)


def test_a_player_an_unmute_sends_nothing_raises_no_tier_and_is_in_no_question() -> None:
    # The lounge is the kitchen node's witness scope; the kitchen is its own.
    bench = Bench.build(extra=[KITCHEN_AIRPLAY])
    with_tv = propose(kitchen_node(), bench.act(K.UNMUTE, SPEAKER, TV))
    with_airplay = propose(kitchen_node(), bench.act(K.UNMUTE, SPEAKER, AIRPLAY))
    airplay_known = {AIRPLAY: 30.0}

    question = asked(bench.evaluate(with_tv))
    alone = approved(bench.evaluate(remembering(with_airplay, airplay_known)))
    both = asked(bench.evaluate(remembering(with_tv, {SPEAKER: 25.0})))

    # The press approves what the approval after it will carry: the TV alone, so the retry finds
    # what the challenge was bound to.
    assert (question.kind, question.entity_ids) == (ConfirmationKind.WITNESS, (TV,))
    assert question.services == (HouseService.MEDIA_VOLUME_MUTE,)
    assert question.prompt == "Press the confirm button to unmute 1 thing in the Lounge."
    assert both.entity_ids == (SPEAKER, TV)
    assert both.prompt == "Press the confirm button to unmute 2 things in the Lounge."
    # Sent nothing, the speaker in the witness scope asks for no press.
    assert (alone.action.tier, alone.action.entity_ids) == (Tier.KEY_ALONE, (AIRPLAY,))
    assert alone.volume_unknown == (SPEAKER,)


def test_a_target_the_service_table_has_nothing_for_is_refused_first() -> None:
    bench = Bench.build()
    work = bench.act(K.UNMUTE, SPEAKER, Elm.lounge_lamp, named=True)

    decision = refused(bench.evaluate(propose(lounge_node(), work)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_an_area_that_holds_both_kinds_sends_each_player_its_own_service() -> None:
    bench = Bench.build()

    mute = bench.evaluate(propose(lounge_node(), bench.act(K.MUTE, SPEAKER, TV)))
    unmuting = propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER, TV))
    unmute = bench.evaluate(remembering(unmuting, {SPEAKER: 25.0}))

    assert sent(mute) == {(SPEAKER,): volume(0.0), (TV,): muted(True)}
    assert sent(unmute) == {(SPEAKER,): volume(0.25), (TV,): muted(False)}
    assert approved(mute).action.tier is approved(unmute).action.tier is Tier.KEY_ALONE


def test_the_clamp_bounds_the_volume_set_back_and_its_stated_maximum_never_applies() -> None:
    # The speaker was at 55 % (set with the number said, which Elm allows up to 60). Nobody says
    # it to unmute, even when the words of the turn hold the number for another reason.
    bench = Bench.build()
    said_55 = clean_claims(transcript="unmute the speaker from room 55")
    unmute = replace(propose(lounge_node(), bench.act(K.UNMUTE, SPEAKER)), claims=said_55)

    decision = approved(bench.evaluate(remembering(unmute, {SPEAKER: 55.0})))

    assert sent(decision) == {(SPEAKER,): volume(0.4)}
    assert decision.adjustment == ValueAdjustment("elm.volume", requested=55.0, applied=40.0)


def test_a_clamp_with_a_floor_holds_a_mute_at_that_floor() -> None:
    floor = NumericClamp("elm.volume", ClampKind.SET_VOLUME, 10.0, 40.0)
    bench = Bench.build(replace(elm_policy(), clamps=(floor,)))

    decision = approved(bench.evaluate(propose(lounge_node(), bench.act(K.MUTE, SPEAKER))))

    assert sent(decision) == {(SPEAKER,): volume(0.1)}
    assert decision.adjustment == ValueAdjustment("elm.volume", requested=0.0, applied=10.0)


def test_with_no_clamp_a_mute_by_volume_needs_the_witness_and_a_real_mute_does_not() -> None:
    bench = Bench.build(NO_CLAMPS, extra=[KITCHEN_AIRPLAY])
    by_volume = propose(kitchen_node(), bench.act(K.MUTE, AIRPLAY))
    real = propose(kitchen_node(), bench.act(K.MUTE, Elm.kitchen_speaker))

    question = asked(bench.evaluate(by_volume))

    assert (question.kind, question.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert question.services == (HouseService.MEDIA_VOLUME_SET,)
    (verdict,) = bench.engine.explain(by_volume, bench.snapshot).verdicts
    assert verdict.rule is VerdictRule.NO_CLAMP
    assert approved(bench.evaluate(real)).action.tier is Tier.KEY_ALONE  # it sets no number


_D = DecisionOutcome


@pytest.mark.parametrize(
    ("client", "document", "player", "expected"),
    [
        (lounge_node(), None, SPEAKER, (_D.APPROVED, Tier.KEY_ALONE)),
        # No clamp: the witness, and the lounge node has none set up.
        (lounge_node(), NO_CLAMPS, SPEAKER, (_D.REFUSED, Tier.WITNESS)),
        # The lounge is the kitchen node's witness scope.
        (kitchen_node(), None, SPEAKER, (_D.NEEDS_CONFIRMATION, Tier.WITNESS)),
        (kitchen_node(), None, AIRPLAY, (_D.APPROVED, Tier.KEY_ALONE)),
        (kitchen_node(), NO_CLAMPS, AIRPLAY, (_D.NEEDS_CONFIRMATION, Tier.WITNESS)),
    ],
    ids=["lounge", "lounge-no-clamp", "kitchen-witness-scope", "kitchen", "kitchen-no-clamp"],
)
def test_a_mute_and_an_unmute_by_volume_are_decided_as_set_volume_is(
    client: Client,
    document: PolicyDocument | None,
    player: EntityId,
    expected: tuple[DecisionOutcome, Tier],
) -> None:
    bench = Bench.build(document, extra=[KITCHEN_AIRPLAY])

    def decided(kind: ActionKind, value: float | None = None) -> tuple[object, ...]:
        asked_for = propose(client, bench.act(kind, player, value=value))
        explained = bench.engine.explain(remembering(asked_for, {player: 20.0}), bench.snapshot)
        rules = tuple(verdict.rule for verdict in explained.verdicts)
        return explained.outcome, explained.tier, explained.reason, explained.services, rules

    set_volume = decided(K.SET_VOLUME, 20.0)

    assert set_volume[:2] == expected
    assert decided(K.MUTE) == set_volume
    assert decided(K.UNMUTE) == set_volume
