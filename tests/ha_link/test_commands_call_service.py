"""The one actuating frame: it can only be a frozen-table service on explicit entity ids.

`ServiceCall` checks itself; the codec checks again, on its own. The tests below forge calls past
the first check to show that the second one stands: remove it and they go red.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.ha_requests import CallService
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonObject
from haso_house.domain.services import (
    SERVICE_DATA,
    TARGET_KEYS,
    DataField,
    HouseService,
    ServiceCall,
)
from haso_house.ha.commands.errors import HaEncodeError
from haso_house.ha.commands.replies import decode
from haso_house.ha.commands.requests import encode

TABLE = {(service.domain, service.service) for service in HouseService}
WIDER_TARGETS = {"area_id", "device_id", "label_id", "floor_id"}
OBJECT_IDS = st.from_regex(r"[a-z0-9_]{1,24}", fullmatch=True)


def _values(spec: DataField) -> st.SearchStrategy[Any]:
    if spec.flag:
        return st.booleans()
    if spec.words:
        return st.sampled_from(sorted(spec.words))
    return st.floats(min_value=spec.low, max_value=spec.high, allow_nan=False)


@st.composite
def service_calls(draw: st.DrawFn) -> ServiceCall:
    """Any call `ServiceCall` itself accepts: any service, 1 to 12 targets, any allowed data."""
    service = draw(st.sampled_from(list(HouseService)))
    object_ids = draw(st.lists(OBJECT_IDS, min_size=1, max_size=12, unique=True))
    data = {
        key: draw(_values(spec))
        for key, spec in SERVICE_DATA[service].items()
        if spec.required or draw(st.booleans())
    }
    return ServiceCall(
        service, tuple(EntityId(f"{service.domain}.{name}") for name in object_ids), data
    )


def forged(call: ServiceCall, **fields: object) -> ServiceCall:
    """Overwrite fields of a frozen call the way only a bug or an attacker would."""
    for name, value in fields.items():
        object.__setattr__(call, name, value)
    return call


def lounge_lamp_on(**data: Any) -> ServiceCall:
    return ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId("light.lounge_lamp"),), data)


@settings(database=None, deadline=None, max_examples=200)
@given(call=service_calls())
def test_every_actuating_frame_is_a_table_service_on_an_explicit_entity_list(
    call: ServiceCall,
) -> None:
    frames: tuple[Any, ...] = encode(CallService(call))
    (frame,) = frames

    assert frame["type"] == "call_service"
    assert (frame["domain"], frame["service"]) in TABLE
    assert (frame["domain"], frame["service"]) == call.service.value
    assert set(frame) <= {"type", "domain", "service", "target", "service_data"}
    target: dict[str, list[str]] = frame["target"]
    assert set(target) == {"entity_id"}
    assert target["entity_id"] == list(call.entity_ids)
    assert all(entity_id.startswith(f"{call.service.domain}.") for entity_id in target["entity_id"])
    data: dict[str, Any] = frame.get("service_data", {})
    assert not TARGET_KEYS & set(data)
    assert set(data) <= set(SERVICE_DATA[call.service])
    assert data == dict(call.data)


@settings(database=None, deadline=None, max_examples=200)
@given(
    call=service_calls(),
    key=st.sampled_from(sorted(TARGET_KEYS)),
    value=st.one_of(st.just("kitchen"), st.just("all"), st.lists(st.just("light.hallway_ceiling"))),
)
def test_a_target_key_forged_into_the_data_never_leaves_the_codec(
    call: ServiceCall, key: str, value: object
) -> None:
    widened = forged(call, data={**call.data, key: value})

    with pytest.raises(HaEncodeError, match="target keys"):
        encode(CallService(widened))


def test_the_frame_for_a_light_is_exactly_what_home_assistant_expects() -> None:
    call = ServiceCall(
        HouseService.LIGHT_TURN_ON,
        (EntityId("light.kitchen_ceiling"), EntityId("light.kitchen_counter")),
        {"brightness_pct": 40},
    )

    assert encode(CallService(call)) == (
        {
            "type": "call_service",
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": ["light.kitchen_ceiling", "light.kitchen_counter"]},
            "service_data": {"brightness_pct": 40},
        },
    )


def test_a_call_without_data_sends_no_data_and_its_reply_decodes_to_nothing() -> None:
    request = CallService(ServiceCall(HouseService.COVER_STOP, (EntityId("cover.lounge_blind"),)))

    (frame,) = encode(request)

    assert "service_data" not in frame
    assert decode(request, [{"context": {"id": "01HZX"}}]) is None


def test_a_service_outside_the_frozen_table_is_refused() -> None:
    call = forged(lounge_lamp_on(), service=("lock", "unlock"))

    with pytest.raises(HaEncodeError, match="frozen service table"):
        encode(CallService(call))


@pytest.mark.parametrize(
    "targets", [(), ("all",), ("light.*",), ("LIGHT.LOUNGE_LAMP",), ("kitchen",)]
)
def test_a_target_that_is_not_an_explicit_entity_id_is_refused(targets: tuple[str, ...]) -> None:
    call = forged(lounge_lamp_on(), entity_ids=targets)

    with pytest.raises(HaEncodeError, match="explicit entity id"):
        encode(CallService(call))


def test_a_target_of_another_domain_is_refused() -> None:
    call = forged(lounge_lamp_on(), entity_ids=("lock.front_door",))

    with pytest.raises(HaEncodeError, match="another domain"):
        encode(CallService(call))


@pytest.mark.parametrize(
    "data",
    [
        {"transition": 5},
        {"brightness_pct": 400},
        {"brightness_pct": True},
        {"brightness_pct": "full"},
    ],
)
def test_data_the_frozen_table_does_not_list_for_the_service_is_refused(data: JsonObject) -> None:
    call = forged(lounge_lamp_on(), data=data)

    with pytest.raises(HaEncodeError, match="does not accept"):
        encode(CallService(call))


def test_a_refusal_never_repeats_a_forged_value() -> None:
    call = forged(lounge_lamp_on(), data={"area_id": "the-whole-of-elm-cottage"})

    with pytest.raises(HaEncodeError) as refusal:
        encode(CallService(call))

    assert "elm-cottage" not in str(refusal.value)
