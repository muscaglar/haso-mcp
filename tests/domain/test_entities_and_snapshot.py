from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    Area,
    AreaId,
    Entity,
    EntityId,
    EntityRef,
    HaConnectionId,
    HouseSnapshot,
    InvalidValueError,
)
from haso_house.testing import ELM_EPOCH, make_entity, make_state

CEILING = make_entity("light.kitchen_ceiling", area="kitchen", platform="hue", supported_features=5)
COUNTER = make_entity("light.kitchen_counter", area="kitchen")
LAMP = make_entity("light.lounge_lamp", area="lounge")


def _snapshot() -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=[LAMP, COUNTER, CEILING],
        areas=[Area(AreaId("kitchen"), "Kitchen")],
        states=[make_state("light.kitchen_ceiling", "on", brightness=128)],
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )


def test_a_unique_id_shared_across_domains_never_resolves_to_the_wrong_entity() -> None:
    # One relay, two entities, one unique id: common in real integrations.
    relay = make_entity("light.porch_relay", platform="shelly", unique_id="relay-7")
    power = make_entity("sensor.porch_relay_power", platform="shelly", unique_id="relay-7")
    snapshot = replace(_snapshot(), entities={e.entity_id: e for e in (power, relay)})

    assert snapshot.by_ref(EntityRef("light", "shelly", "relay-7")) is relay
    assert snapshot.by_ref(EntityRef("sensor", "shelly", "relay-7")) is power
    assert snapshot.by_ref(EntityRef("switch", "shelly", "relay-7")) is None


def test_an_entity_cannot_carry_a_reference_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        Entity(EntityId("light.kitchen_ceiling"), EntityRef("sensor", "hue", "x"), "Ceiling")
