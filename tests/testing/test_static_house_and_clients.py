"""The port rules of the target lookup and the client directory, double AND real thing alike.

The use cases are tested on `SimpleLookup` and `StaticClientDirectory`. Each rule below is one
the PORT makes, so the resolver and the key registry must answer it the same way; their own
tests hold what only they know (aliases, ranking, what an action means; files, polling, telemetry).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta

import pytest

from haso_house.domain import (
    ALL_AREAS,
    AreaId,
    ClientId,
    ClientsDocument,
    EntityId,
    FindRequest,
    KeyStatus,
    ResolutionStatus,
    TargetSelector,
)
from haso_house.keys import KeyRegistry
from haso_house.ports import ClientDirectory, TargetLookup
from haso_house.resolver import TargetResolver
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    RETIRED_NODE_KEY,
    Elm,
    FakeClock,
    InMemoryKeySource,
    RecordingTelemetry,
    SimpleLookup,
    StaticClientDirectory,
    client_entry,
    clients_document,
    elm_clients,
    elm_snapshot,
    kitchen_node,
    voice_client,
)

SNAPSHOT = elm_snapshot(FakeClock())
KITCHEN = kitchen_node()
LIGHTS_IN_THE_KITCHEN = {Elm.kitchen_ceiling, "light.kitchen_counter", "light.kitchen_table"}

type Edit = Callable[[ClientsDocument], Awaitable[None]]
"""Put another clients.yaml in force, the way each directory learns of an edit."""


@pytest.fixture(params=["double", "real"])
def lookup(request: pytest.FixtureRequest) -> TargetLookup:
    if request.param == "double":
        return SimpleLookup()
    return TargetResolver(FakeClock(), RecordingTelemetry())


async def _directory(
    kind: str, document: ClientsDocument, clock: FakeClock
) -> tuple[ClientDirectory, Edit]:
    if kind == "double":
        double = StaticClientDirectory(document, clock)

        async def swap(edited: ClientsDocument) -> None:
            double.replace(edited)

        return double, swap
    source = InMemoryKeySource(document)
    registry = KeyRegistry(source, clock, RecordingTelemetry())
    await registry.reload()

    async def poll(edited: ClientsDocument) -> None:
        source.replace(edited)
        assert await registry.reload_if_changed(), "the poll did not notice the edit"

    return registry, poll


def test_explicit_ids_are_all_found_or_the_unknown_ones_are_named(lookup: TargetLookup) -> None:
    attic = EntityId("light.attic")

    found = lookup.resolve(TargetSelector((Elm.kitchen_ceiling, Elm.front_door)), KITCHEN, SNAPSHOT)
    missing = lookup.resolve(TargetSelector((Elm.kitchen_ceiling, attic)), KITCHEN, SNAPSHOT)

    assert found.status is ResolutionStatus.MATCHED
    assert set(found.entity_ids) == {Elm.kitchen_ceiling, Elm.front_door}, "no permission applied"
    assert (missing.status, missing.unknown_ids) == (ResolutionStatus.UNKNOWN_ENTITY, (attic,))
    assert missing.entities == (), "never the part that does exist"


def test_an_absent_area_is_the_callers_own_room_and_nothing_is_truncated(
    lookup: TargetLookup,
) -> None:
    own = lookup.resolve(TargetSelector(domain="light"), KITCHEN, SNAPSHOT)
    everywhere = lookup.resolve(TargetSelector(area=ALL_AREAS, domain="light"), KITCHEN, SNAPSHOT)

    assert own.area_id == "kitchen"
    assert set(own.entity_ids) == LIGHTS_IN_THE_KITCHEN
    assert len(everywhere.entities) == 14, "more than any entity cap, and still all of them"
    assert everywhere.area_id is None


@pytest.mark.parametrize(
    ("selector", "status"),
    [
        (TargetSelector(), ResolutionStatus.EMPTY_SELECTOR),
        (TargetSelector(area="cellar"), ResolutionStatus.UNKNOWN_AREA),
        (TargetSelector(domain="vacuum"), ResolutionStatus.NO_MATCH),
        (TargetSelector(area="lounge", name="no such lamp"), ResolutionStatus.NO_MATCH),
    ],
)
def test_a_selector_that_finds_nothing_says_why(
    lookup: TargetLookup, selector: TargetSelector, status: ResolutionStatus
) -> None:
    resolution = lookup.resolve(selector, KITCHEN, SNAPSHOT)

    assert (resolution.status, resolution.entities) == (status, ())


def test_a_name_is_matched_whole_in_any_case_inside_the_area_that_was_named(
    lookup: TargetLookup,
) -> None:
    named = lookup.resolve(TargetSelector(area="lounge", name="LOUNGE lamp"), KITCHEN, SNAPSHOT)
    elsewhere = lookup.resolve(TargetSelector(name="lounge lamp"), KITCHEN, SNAPSHOT)

    assert named.entity_ids == (Elm.lounge_lamp,)
    assert elsewhere.status is ResolutionStatus.NO_MATCH, "the kitchen node's own room has none"


def test_find_searches_only_what_it_is_handed_and_counts_only_that(lookup: TargetLookup) -> None:
    readable = SNAPSHOT.entities_in(AreaId("kitchen"))

    cut = lookup.find(FindRequest(query="kitchen", limit=2), KITCHEN, readable, SNAPSHOT)
    lights = lookup.find(FindRequest(domain="light", area="kitchen"), KITCHEN, readable, SNAPSHOT)
    nothing = lookup.find(FindRequest(query="garage"), KITCHEN, readable, SNAPSHOT)

    assert len(cut.hits) == 2
    assert cut.total == len(readable), "the total never counts what was not searchable"
    assert cut.truncated
    assert {hit.entity_id for hit in lights.hits} == LIGHTS_IN_THE_KITCHEN
    assert not lights.truncated
    assert (nothing.hits, nothing.total) == ((), 0), "the garage door exists, and was not handed in"


@pytest.mark.parametrize("kind", ["double", "real"])
async def test_a_key_is_valid_until_the_very_second_it_expires_and_still_names_its_owner(
    kind: str,
) -> None:
    clock = FakeClock()
    expiring = client_entry(
        voice_client("study-node", area="study"),
        "a-short-lived-key",
        not_after=clock.now() + timedelta(seconds=60),
    )
    directory, _ = await _directory(kind, replace(elm_clients(), entries=(expiring,)), clock)

    await clock.advance(59)
    in_time = directory.authenticate("a-short-lived-key")
    await clock.advance(1)
    expired = directory.authenticate("a-short-lived-key")
    unknown = directory.authenticate("never-issued")

    assert in_time.status is KeyStatus.VALID
    assert in_time.principal is not None
    assert (expired.status, expired.principal) == (KeyStatus.EXPIRED, None)
    assert expired.client == in_time.client, "an expired key is still attributed to its owner"
    assert (unknown.status, unknown.client) == (KeyStatus.UNKNOWN, None)


@pytest.mark.parametrize("kind", ["double", "real"])
async def test_both_keys_of_a_rotation_open_the_same_client_and_a_suspended_one_is_flagged(
    kind: str,
) -> None:
    directory, _ = await _directory(kind, elm_clients(), FakeClock())

    first = directory.authenticate(KITCHEN_NODE_KEY).principal
    second = directory.authenticate(KITCHEN_NODE_NEXT_KEY).principal
    retired = directory.authenticate(RETIRED_NODE_KEY)

    assert first is not None
    assert first == second
    assert not first.suspended
    assert retired.status is KeyStatus.VALID, "suspending is admission's business, not the key's"
    assert retired.principal is not None
    assert retired.principal.suspended
    assert directory.serial == 3
    assert [client.client_id for client in directory.everyone()][:2] == [
        "kitchen-node",
        "lounge-node",
    ]


@pytest.mark.parametrize("kind", ["double", "real"])
async def test_an_edit_of_the_clients_file_revokes_a_client_and_its_key(kind: str) -> None:
    directory, edit = await _directory(kind, elm_clients(), FakeClock())
    assert directory.get(ClientId("kitchen-node")) == kitchen_node()

    await edit(clients_document(serial=4))

    assert directory.get(ClientId("kitchen-node")) is None
    assert directory.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN
    assert (directory.serial, directory.everyone()) == (4, ())
