from __future__ import annotations

import re

from haso_house.identifiers import ID_BYTES, RandomIdSource
from haso_house.ports.ids import IdSource
from haso_house.testing.fake_ids import SequentialIdSource


def test_production_ids_are_url_safe_distinct_and_carry_128_bits() -> None:
    source: IdSource = RandomIdSource()

    minted = {source.new_id() for _ in range(500)}

    assert len(minted) == 500
    assert ID_BYTES * 8 == 128
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{22}", value) for value in minted)


def test_test_ids_are_predictable_and_remembered() -> None:
    source: IdSource = SequentialIdSource("challenge")

    assert [source.new_id(), source.new_id()] == ["challenge-1", "challenge-2"]
    assert SequentialIdSource().new_id() == "id-1"
    assert isinstance(source, SequentialIdSource)
    assert source.minted == ["challenge-1", "challenge-2"]
