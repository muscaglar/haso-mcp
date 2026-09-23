from __future__ import annotations

import pytest

from haso_house.domain import EntityId, InvalidValueError, parse_entity_id


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("light.kitchen_ceiling", True),
        ("binary_sensor.kitchen_confirm_button", True),
        ("all", False),
        ("light.*", False),
        ("light.", False),
        (".kitchen", False),
        ("Light.Kitchen", False),
        ("light.kitchen ceiling", False),
        ("a.b.c", False),
        ("", False),
    ],
)
def test_only_one_concrete_entity_id_is_accepted(text: str, ok: bool) -> None:
    if ok:
        assert parse_entity_id(text) == EntityId(text)
    else:
        with pytest.raises(InvalidValueError):
            parse_entity_id(text)
