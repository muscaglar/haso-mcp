"""`plan_look`: a look becomes `light.turn_on` with what ONE light is sent, or nothing at all.

The whole look is held to the frozen fields whatever the light takes of it: a light that cannot
take a part is no reason to let that part through. What is planned is always a valid call.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    SERVICE_DATA,
    EntityId,
    HouseService,
    LightLook,
    LookPart,
    ServiceCall,
)
from haso_house.service_table import PlannedService, plan_look

B, T, C = LookPart.BRIGHTNESS, LookPart.COLOR_TEMP, LookPart.COLOR
NONE = frozenset[LookPart]()
ON = HouseService.LIGHT_TURN_ON
EVERYTHING = frozenset(LookPart)
LOOK = LightLook(brightness=30.0, color_temp=2700.4, color=(255, 140, 0))


@pytest.mark.parametrize(
    ("sent", "data"),
    [
        pytest.param({B, C}, {"brightness_pct": 30.0, "rgb_color": (255, 140, 0)}, id="colour"),
        pytest.param({B, T}, {"brightness_pct": 30.0, "color_temp_kelvin": 2700}, id="white"),
        pytest.param({B}, {"brightness_pct": 30.0}, id="a dimmer"),
        pytest.param(NONE, {}, id="a switch: on, and nothing else"),
    ],
)
def test_a_light_is_sent_the_parts_it_takes_in_home_assistants_own_field_names(
    sent: set[LookPart], data: dict[str, Any]
) -> None:
    planned = plan_look(LOOK, sent)

    assert planned == PlannedService(ON, data)
    assert ServiceCall(ON, (EntityId("light.lounge_lamp"),), data).data == data


def test_a_colour_temperature_is_sent_in_whole_kelvin() -> None:
    planned = plan_look(LightLook(color_temp=2700.6), {T})

    assert planned is not None
    assert planned.data == {"color_temp_kelvin": 2701}
    assert isinstance(planned.data["color_temp_kelvin"], int)


@pytest.mark.parametrize(
    "look",
    [
        pytest.param(LightLook(brightness=100.5, color=(255, 0, 0)), id="too bright"),
        pytest.param(LightLook(brightness=-1), id="darker than off"),
        pytest.param(LightLook(color_temp=999.4), id="a white below 1000 kelvin"),
        pytest.param(LightLook(color_temp=10000.6), id="a white above 10000 kelvin"),
        pytest.param(LightLook(color_temp=1e308), id="a white no light has"),
    ],
)
def test_a_part_outside_its_field_is_refused_for_every_light_even_one_that_takes_none(
    look: LightLook,
) -> None:
    assert plan_look(look, EVERYTHING) is None
    assert plan_look(look, NONE) is None  # a switch is no way round the range


looks = (
    st.tuples(
        st.none() | st.floats(-10, 110),
        st.none() | st.floats(500, 12000),
        st.none() | st.tuples(*[st.integers(0, 255)] * 3).filter(any),
    )
    .filter(lambda parts: any(part is not None for part in parts))
    .map(lambda parts: LightLook(*parts))
)
"""Looks, inside their fields and a little outside them."""


@settings(derandomize=True, database=None, deadline=None, max_examples=400)
@given(look=looks, sent=st.frozensets(st.sampled_from(sorted(LookPart))))
def test_whatever_a_look_is_planned_as_is_a_valid_call_of_the_frozen_table(
    look: LightLook, sent: frozenset[LookPart]
) -> None:
    planned = plan_look(look, sent)

    if planned is None:
        return
    assert planned.service is ON
    assert set(planned.data) <= set(SERVICE_DATA[ON])
    fields = {"brightness_pct": B, "color_temp_kelvin": T, "rgb_color": C}
    sending = sent & look.parts
    expected = sending - {T} if C in sending else sending  # one colour per call: the colour
    assert {fields[key] for key in planned.data} == expected
    ServiceCall(ON, (EntityId("light.lounge_lamp"),), planned.data)  # raises if a range is wrong


def test_a_colour_and_a_white_are_never_sent_in_one_call() -> None:
    # Home Assistant refuses the two together; the look's own rule already chooses the colour.
    planned = plan_look(LOOK, EVERYTHING)

    assert planned == PlannedService(ON, {"brightness_pct": 30.0, "rgb_color": (255, 140, 0)})
