"""The doubles of the mirror, the resolver and the client directory keep their ports' promises."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.actions import ALL_AREAS, TargetSelector
from haso_house.domain.client_keys import KeyStatus
from haso_house.domain.ids import AreaId, ClientId, EntityId
from haso_house.domain.resolution import FindRequest, ResolutionStatus
from haso_house.ports.actuation_path import HouseNotSyncedError, HouseView, TargetLookup
from haso_house.ports.client_state import ClientDirectory
from haso_house.testing.builders import client_entry, clients_document, voice_client
from haso_house.testing.elm_cottage import (
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    RETIRED_NODE_KEY,
    Elm,
    elm_clients,
    elm_snapshot,
    kitchen_node,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.static_clients import StaticClientDirectory
from haso_house.testing.static_house import SimpleLookup, StaticHouseView

SNAPSHOT = elm_snapshot(FakeClock())
KITCHEN = kitchen_node()


def test_the_elm_snapshot_is_the_furnished_house() -> None:
    assert SNAPSHOT.entity(Elm.kitchen_ceiling) is not None
    assert SNAPSHOT.state(Elm.front_door) is not None
    assert SNAPSHOT.connection_id == "fake-connection-1"
    assert elm_snapshot(FakeClock(), generation=4).generation == 4


def test_a_static_view_serves_its_snapshot_and_counts_how_often() -> None:
    view = StaticHouseView(SNAPSHOT)
    port: HouseView = view

    assert port.is_synced
    assert port.snapshot() is SNAPSHOT
    assert port.snapshot() is SNAPSHOT
    assert view.taken == 2


def test_a_static_view_without_a_snapshot_is_an_unsynced_mirror() -> None:
    view = StaticHouseView(None)

    assert not view.is_synced
    with pytest.raises(HouseNotSyncedError):
        view.snapshot()
    view.replace(SNAPSHOT)
    assert view.snapshot() is SNAPSHOT


def test_the_simple_lookup_resolves_explicit_ids_or_says_which_are_unknown() -> None:
    lookup: TargetLookup = SimpleLookup()
    attic = EntityId("light.attic")

    found = lookup.resolve(TargetSelector((Elm.kitchen_ceiling, Elm.front_door)), KITCHEN, SNAPSHOT)
    missing = lookup.resolve(TargetSelector((Elm.kitchen_ceiling, attic)), KITCHEN, SNAPSHOT)

    assert found.status is ResolutionStatus.MATCHED
    assert found.entity_ids == (Elm.kitchen_ceiling, Elm.front_door), "no permission is applied"
    assert (missing.status, missing.unknown_ids) == (ResolutionStatus.UNKNOWN_ENTITY, (attic,))


def test_an_absent_area_is_the_callers_own_room_and_nothing_is_truncated() -> None:
    lookup = SimpleLookup()

    own = lookup.resolve(TargetSelector(domain="light"), KITCHEN, SNAPSHOT)
    everywhere = lookup.resolve(TargetSelector(area=ALL_AREAS, domain="light"), KITCHEN, SNAPSHOT)

    assert own.area_id == "kitchen"
    assert len(own.entities) == 3
    assert len(everywhere.entities) == 14
    assert everywhere.area_id is None


def test_the_simple_lookup_knows_the_other_ways_a_selector_can_end() -> None:
    lookup = SimpleLookup()

    assert lookup.resolve(TargetSelector(), KITCHEN, SNAPSHOT).status is (
        ResolutionStatus.EMPTY_SELECTOR
    )
    assert lookup.resolve(TargetSelector(area="cellar"), KITCHEN, SNAPSHOT).status is (
        ResolutionStatus.UNKNOWN_AREA
    )
    assert lookup.resolve(TargetSelector(domain="vacuum"), KITCHEN, SNAPSHOT).status is (
        ResolutionStatus.NO_MATCH
    )
    named = lookup.resolve(TargetSelector(area="lounge", name="lounge lamp"), KITCHEN, SNAPSHOT)
    assert named.entity_ids == (Elm.lounge_lamp,)


def test_find_searches_only_what_it_is_handed_and_counts_only_that() -> None:
    lookup: TargetLookup = SimpleLookup()
    readable = SNAPSHOT.entities_in(AreaId("kitchen"))

    result = lookup.find(FindRequest(query="kitchen", limit=2), KITCHEN, readable, SNAPSHOT)
    lights = lookup.find(FindRequest(domain="light", area="kitchen"), KITCHEN, readable, SNAPSHOT)
    nothing = lookup.find(FindRequest(query="garage"), KITCHEN, readable, SNAPSHOT)

    assert len(result.hits) == 2
    assert result.total == len(readable), "the total never counts what was not searchable"
    assert result.truncated
    assert [hit.domain for hit in lights.hits] == ["light"] * 3
    assert (nothing.hits, nothing.total) == ((), 0)


def test_the_static_directory_tells_a_valid_key_from_an_expired_and_an_unknown_one() -> None:
    clock = FakeClock()
    expiring = client_entry(
        voice_client("study-node", area="study"), "a-short-lived-key", not_after=clock.now()
    )
    directory = StaticClientDirectory(replace(elm_clients(), entries=(expiring,)), clock)
    port: ClientDirectory = directory

    expired = port.authenticate("a-short-lived-key")
    unknown = port.authenticate("never-issued")

    assert (expired.status, expired.principal) == (KeyStatus.EXPIRED, None)
    assert expired.client is not None, "an expired key is still attributed to its owner"
    assert (unknown.status, unknown.client) == (KeyStatus.UNKNOWN, None)


def test_both_keys_of_a_rotation_open_the_same_client_and_a_suspended_one_is_flagged() -> None:
    directory = StaticClientDirectory(elm_clients(), FakeClock())

    first = directory.authenticate(KITCHEN_NODE_KEY).principal
    second = directory.authenticate(KITCHEN_NODE_NEXT_KEY).principal
    retired = directory.authenticate(RETIRED_NODE_KEY).principal

    assert first is not None
    assert first == second
    assert retired is not None
    assert retired.suspended
    assert directory.serial == 3
    assert [client.client_id for client in directory.everyone()][:2] == [
        "kitchen-node",
        "lounge-node",
    ]


def test_a_reload_can_revoke_a_client() -> None:
    clock = FakeClock()
    directory = StaticClientDirectory(elm_clients(), clock)
    assert directory.get(ClientId("kitchen-node")) == kitchen_node()

    directory.replace(clients_document(serial=4))

    assert directory.get(ClientId("kitchen-node")) is None
    assert directory.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN
    assert directory.serial == 4
