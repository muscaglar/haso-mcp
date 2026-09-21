"""The number of resolved entities alone places a call in a tier, or in none."""

from __future__ import annotations

import pytest

from haso_house.domain.tiers import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, Tier
from haso_house.policy.blast_radius import tier_for_count


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5, 6])
def test_one_to_six_entities_run_on_the_key_alone(count: int) -> None:
    assert tier_for_count(count) is Tier.KEY_ALONE


@pytest.mark.parametrize("count", [7, 8, 9, 10, 11, 12])
def test_seven_to_twelve_entities_need_a_witness(count: int) -> None:
    assert tier_for_count(count) is Tier.WITNESS


@pytest.mark.parametrize("count", [13, 14, 100, 10_000])
def test_more_than_twelve_entities_have_no_tier_at_all(count: int) -> None:
    assert tier_for_count(count) is None


@pytest.mark.parametrize("count", [0, -1, -12])
def test_nothing_to_act_on_has_no_tier(count: int) -> None:
    assert tier_for_count(count) is None


def test_the_boundaries_are_the_domains_limits_and_not_a_copy_of_them() -> None:
    assert tier_for_count(KEY_ALONE_MAX_ENTITIES) is Tier.KEY_ALONE
    assert tier_for_count(KEY_ALONE_MAX_ENTITIES + 1) is Tier.WITNESS
    assert tier_for_count(WITNESS_MAX_ENTITIES) is Tier.WITNESS
    assert tier_for_count(WITNESS_MAX_ENTITIES + 1) is None


def test_a_wider_call_never_gets_a_lower_tier() -> None:
    ranks = [tier.rank for count in range(1, 13) if (tier := tier_for_count(count)) is not None]

    assert ranks == sorted(ranks)
    assert len(ranks) == WITNESS_MAX_ENTITIES
