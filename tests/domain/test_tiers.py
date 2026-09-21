from __future__ import annotations

from haso_house.domain.tiers import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, Tier, strictest


def test_tiers_are_ordered_key_alone_then_witness_then_never() -> None:
    assert Tier.KEY_ALONE.rank < Tier.WITNESS.rank < Tier.NEVER.rank


def test_the_tier_of_a_set_is_its_strictest_member() -> None:
    assert strictest(Tier.KEY_ALONE) is Tier.KEY_ALONE
    assert strictest(Tier.KEY_ALONE, Tier.WITNESS, Tier.KEY_ALONE) is Tier.WITNESS
    assert strictest(Tier.WITNESS, Tier.NEVER) is Tier.NEVER


def test_the_entity_limits_are_six_and_twelve() -> None:
    assert (KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES) == (6, 12)
