from __future__ import annotations

import re

from haso_house.clock import ID_BYTES, RandomIdSource
from haso_house.ports import IdSource


def test_production_ids_are_url_safe_distinct_and_carry_128_bits() -> None:
    source: IdSource = RandomIdSource()

    minted = {source.new_id() for _ in range(500)}

    assert len(minted) == 500
    assert ID_BYTES * 8 == 128
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{22}", value) for value in minted)
