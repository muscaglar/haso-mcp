from __future__ import annotations

import pytest

from haso_house.domain import (
    EMPTY_OBJECT,
    EntityId,
    InvalidValueError,
    frozen_object,
    parse_entity_id,
)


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


def test_a_frozen_object_cannot_be_changed_and_does_not_alias_its_source() -> None:
    source = {"brightness_pct": 40}
    frozen = frozen_object(source)
    source["brightness_pct"] = 100

    assert frozen["brightness_pct"] == 40
    with pytest.raises(TypeError):
        frozen["brightness_pct"] = 100  # type: ignore[index]  # the assignment is the test
    assert dict(EMPTY_OBJECT) == {}
