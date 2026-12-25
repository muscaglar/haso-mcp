from __future__ import annotations

from dataclasses import replace
from typing import Any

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
    mutes_by_volume,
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


@pytest.mark.parametrize(
    ("attributes", "members"),
    [
        ({"entity_id": ["light.a", "light.b"]}, ("light.a", "light.b")),
        ({"entity_id": []}, ()),
        ({"entity_id": ["light.a", 7, None]}, ("light.a", "7", "None")),  # as long as it was
        ({"entity_id": "light.a"}, None),  # no list, and not eight members of one letter each
        ({}, None),
    ],
)
def test_the_members_an_entity_lists_are_never_fewer_than_its_state_says(
    attributes: dict[str, Any], members: tuple[str, ...] | None
) -> None:
    state = make_state("light.kitchen_ceiling", "on", **attributes)
    snapshot = replace(_snapshot(), states={state.entity_id: state})

    assert snapshot.members_of(state.entity_id) == members
    assert snapshot.members_of(EntityId("light.never_seen")) is None


def test_an_entity_cannot_carry_a_reference_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        Entity(EntityId("light.kitchen_ceiling"), EntityRef("sensor", "hue", "x"), "Ceiling")


@pytest.mark.parametrize(
    ("entity_id", "features", "by_volume"),
    [
        # PAUSE, VOLUME_SET and PLAY, as Home Assistant's Apple TV integration says of a HomePod
        ("media_player.lounge_speaker", 1 | 4 | 16384, True),
        ("media_player.lounge_speaker", 4, True),
        ("media_player.kitchen_speaker", 1 | 4 | 8 | 16384, False),  # it can mute: VOLUME_MUTE
        ("media_player.lounge_tv", 0, False),  # it says no volume either: `volume_mute` it is
        ("media_player.radio", 8, False),
        ("climate.lounge_thermostat", 4, False),  # bit 4 of another domain is another feature
    ],
)
def test_only_a_media_player_that_takes_a_volume_and_cannot_mute_is_muted_by_its_volume(
    entity_id: str, features: int, by_volume: bool
) -> None:
    assert mutes_by_volume(make_entity(entity_id, supported_features=features)) is by_volume
