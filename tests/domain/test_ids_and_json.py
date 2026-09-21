from __future__ import annotations

import pytest

from haso_house.domain.errors import HasoError, InvalidValueError
from haso_house.domain.ids import EntityId, entity_domain, parse_entity_id
from haso_house.domain.json_types import EMPTY_OBJECT, frozen_object


def test_a_well_formed_entity_id_is_accepted() -> None:
    assert parse_entity_id("light.kitchen_ceiling") == EntityId("light.kitchen_ceiling")


@pytest.mark.parametrize(
    "text",
    ["all", "light.*", "light.", ".kitchen", "Light.Kitchen", "light.kitchen ceiling", "a.b.c", ""],
)
def test_anything_that_is_not_one_concrete_entity_is_refused(text: str) -> None:
    with pytest.raises(InvalidValueError):
        parse_entity_id(text)


def test_an_invalid_value_is_both_a_project_error_and_a_value_error() -> None:
    assert issubclass(InvalidValueError, HasoError)
    assert issubclass(InvalidValueError, ValueError)


def test_the_domain_is_the_part_before_the_dot() -> None:
    assert entity_domain(EntityId("cover.garage_door")) == "cover"


def test_a_frozen_object_cannot_be_changed_and_does_not_alias_its_source() -> None:
    source = {"brightness_pct": 40}
    frozen = frozen_object(source)
    source["brightness_pct"] = 100

    assert frozen["brightness_pct"] == 40
    with pytest.raises(TypeError):
        frozen["brightness_pct"] = 100  # type: ignore[index]  # the assignment is the test
    assert dict(EMPTY_OBJECT) == {}
