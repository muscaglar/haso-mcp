"""`TargetResolver.resolve`: every match, the caller's own room from its key, no permission."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.actions import ALL_AREAS, TargetSelector
from haso_house.domain.clients import Client
from haso_house.domain.entities import Area
from haso_house.domain.ids import AreaId, EntityId, HaConnectionId
from haso_house.domain.resolution import Resolution, ResolutionStatus
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import TargetLookup
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.resolver import TargetResolver
from haso_house.testing.builders import make_entity, operator_client, voice_client
from haso_house.testing.elm_cottage import Elm, elm_snapshot, kitchen_node, lounge_node
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry

SNAPSHOT = elm_snapshot(FakeClock())
KITCHEN = kitchen_node()
LOUNGE = lounge_node()
ATTIC = EntityId("light.attic")
CELLAR = EntityId("light.cellar")
KITCHEN_LIGHTS = (
    EntityId("light.kitchen_ceiling"),
    EntityId("light.kitchen_counter"),
    EntityId("light.kitchen_table"),
)


def _resolver() -> TargetResolver:
    return TargetResolver(FakeClock(), RecordingTelemetry())


def _resolve(selector: TargetSelector, snapshot: HouseSnapshot = SNAPSHOT) -> Resolution:
    return _resolver().resolve(selector, KITCHEN, snapshot)


def _house(
    *entities: tuple[str, str | None, tuple[str, ...]], areas: tuple[Area, ...]
) -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=[make_entity(i, area=area, aliases=aliases) for i, area, aliases in entities],
        areas=areas,
        states=(),
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("fake-connection-1"),
    )


def test_the_resolver_is_a_target_lookup() -> None:
    lookup: TargetLookup = TargetResolver(FakeClock(), RecordingTelemetry())

    assert lookup.resolve(TargetSelector(), KITCHEN, SNAPSHOT).status is (
        ResolutionStatus.EMPTY_SELECTOR
    )


def test_every_light_in_the_house_resolves_and_none_is_trimmed() -> None:
    everywhere = _resolve(TargetSelector(area=ALL_AREAS, domain="light"))

    assert everywhere.status is ResolutionStatus.MATCHED
    assert len(everywhere.entities) == 14, "thirteen lights and the door release that poses as one"
    assert Elm.door_release in everywhere.entity_ids
    assert everywhere.entity_ids == tuple(sorted(everywhere.entity_ids))
    assert everywhere.area_id is None


def test_the_whole_house_is_every_entity_including_those_in_no_room() -> None:
    everything = _resolve(TargetSelector(area=ALL_AREAS))

    assert len(everything.entities) == len(SNAPSHOT.entities)
    assert Elm.garage_door in everything.entity_ids, "the garage door has no area"


def test_no_area_means_the_room_of_whoever_is_asking() -> None:
    resolver = _resolver()
    lights = TargetSelector(domain="light")

    from_kitchen = resolver.resolve(lights, KITCHEN, SNAPSHOT)
    from_lounge = resolver.resolve(lights, LOUNGE, SNAPSHOT)

    assert (from_kitchen.area_id, from_kitchen.entity_ids) == ("kitchen", KITCHEN_LIGHTS)
    assert from_lounge.area_id == "lounge"
    assert {entity.area_id for entity in from_lounge.entities} == {"lounge"}


def test_no_argument_can_move_the_caller_to_another_room() -> None:
    lamp_by_name = _resolve(TargetSelector(name="Lounge Lamp"))
    lamp_by_domain = _resolve(TargetSelector(domain="lounge"))

    assert (lamp_by_name.status, lamp_by_name.area_id) == (ResolutionStatus.NO_MATCH, "kitchen")
    assert (lamp_by_domain.status, lamp_by_domain.area_id) == (ResolutionStatus.NO_MATCH, "kitchen")
    assert _resolve(TargetSelector(area="lounge", name="Lounge Lamp")).entity_ids == (
        Elm.lounge_lamp,
    ), "another room has to be NAMED, and policy then sees where the targets are"


def test_a_caller_without_a_room_is_never_given_a_wider_search_instead() -> None:
    resolver = _resolver()
    lights = TargetSelector(domain="light")

    roomless = resolver.resolve(lights, operator_client(), SNAPSHOT)
    stale = resolver.resolve(lights, voice_client("attic-node", area="attic"), SNAPSHOT)

    assert (roomless.status, roomless.entities) == (ResolutionStatus.UNKNOWN_AREA, ())
    assert (stale.status, stale.entities) == (ResolutionStatus.UNKNOWN_AREA, ())


def test_unknown_explicit_ids_are_listed_and_nothing_is_resolved() -> None:
    result = _resolve(TargetSelector((CELLAR, Elm.kitchen_ceiling, ATTIC, CELLAR)))

    assert result.status is ResolutionStatus.UNKNOWN_ENTITY
    assert result.unknown_ids == (CELLAR, ATTIC), "each once, in the order they were given"
    assert result.entities == ()


def test_explicit_ids_win_over_everything_else_and_come_back_once_each_in_order() -> None:
    selector = TargetSelector(
        (Elm.lounge_lamp, Elm.kitchen_ceiling, Elm.lounge_lamp), area="study", domain="cover"
    )

    result = _resolve(selector)

    assert result.entity_ids == (Elm.kitchen_ceiling, Elm.lounge_lamp)
    assert result.area_id is None


def test_an_unknown_area_and_an_empty_selector_are_told_apart() -> None:
    assert _resolve(TargetSelector(area="cellar")).status is ResolutionStatus.UNKNOWN_AREA
    assert _resolve(TargetSelector(area="", domain="light")).status is (
        ResolutionStatus.UNKNOWN_AREA
    ), "only an ABSENT area means the caller's own room"
    assert _resolve(TargetSelector()).status is ResolutionStatus.EMPTY_SELECTOR
    assert _resolve(TargetSelector(domain="vacuum")).status is ResolutionStatus.NO_MATCH


def test_areas_match_by_id_name_or_alias_in_any_case() -> None:
    lounge = _resolve(TargetSelector(area="lounge")).entity_ids

    assert lounge
    for said in ("Lounge", "LOUNGE", "living room", "Living  Room", " living ROOM "):
        result = _resolve(TargetSelector(area=said))
        assert (result.area_id, result.entity_ids) == ("lounge", lounge), said


def test_entities_match_by_name_or_alias_in_any_case_and_by_nothing_looser() -> None:
    house = _house(
        ("light.kitchen_ceiling", "kitchen", ("big light", "Main Light")),
        ("light.kitchen_counter", "kitchen", ()),
        areas=(Area(AreaId("kitchen"), "Kitchen"),),
    )

    for said in ("Kitchen Ceiling", "kitchen  ceiling", "BIG LIGHT", "main light"):
        assert _resolve(TargetSelector(name=said), house).entity_ids == (Elm.kitchen_ceiling,)
    for said in ("ceiling", "kitchen", "light", "kitchen ceiling light"):
        assert _resolve(TargetSelector(name=said), house).status is ResolutionStatus.NO_MATCH, (
            "an action never lands on something that was only nearly named"
        )
    blank = _resolve(TargetSelector(domain="light", name=""), house)
    assert blank.status is ResolutionStatus.NO_MATCH, "a blank name is not the same as no name"


def test_the_domain_narrows_in_any_case() -> None:
    assert _resolve(TargetSelector(domain="LIGHT")).entity_ids == KITCHEN_LIGHTS
    assert _resolve(TargetSelector(domain="media_player")).entity_ids == (Elm.kitchen_speaker,)


def test_rooms_that_share_an_alias_are_all_meant() -> None:
    house = _house(
        ("light.study_desk", "study", ()),
        ("light.bedroom_lamp", "bedroom", ()),
        ("light.kitchen_table", "kitchen", ()),
        areas=(
            Area(AreaId("study"), "Study", aliases=("upstairs",)),
            Area(AreaId("bedroom"), "Bedroom", aliases=("Upstairs",)),
            Area(AreaId("kitchen"), "Kitchen"),
        ),
    )

    upstairs = _resolve(TargetSelector(area="upstairs"), house)

    assert upstairs.entity_ids == ("light.bedroom_lamp", "light.study_desk")
    assert upstairs.area_id is None, "no single area applied"


def test_the_old_id_of_a_renamed_room_does_not_widen_what_another_room_is_called() -> None:
    # Home Assistant keeps an area's id for good: the room with the id "study" is the guest
    # room now, and a NEW room is called "Study".
    house = _house(
        ("light.guest_bed", "study", ()),
        ("light.desk", "study_2", ()),
        areas=(Area(AreaId("study"), "Guest Room"), Area(AreaId("study_2"), "Study")),
    )

    study = _resolve(TargetSelector(area="Study", domain="light"), house)
    guest_room = _resolve(TargetSelector(area="guest room"), house)
    by_id = _resolve(TargetSelector(area="STUDY_2"), house)

    assert (study.area_id, study.entity_ids) == ("study_2", ("light.desk",)), (
        "whoever asks for the study does not get the guest room with it"
    )
    assert guest_room.entity_ids == ("light.guest_bed",)
    assert by_id.entity_ids == ("light.desk",), "an id still works when nothing is CALLED that"


def test_resolution_applies_no_permission() -> None:
    resolver = _resolver()
    suspended = voice_client("retired-node", area="study", suspended=True)

    hallway = resolver.resolve(TargetSelector(area="hallway"), LOUNGE, SNAPSHOT)
    named = resolver.resolve(TargetSelector((Elm.front_door, Elm.garage_door)), LOUNGE, SNAPSHOT)
    rack = resolver.resolve(TargetSelector(domain="switch"), suspended, SNAPSHOT)

    assert not LOUNGE.witness_scope.areas, "the lounge node may touch nothing in the hallway"
    assert {Elm.front_door, Elm.door_release} <= set(hallway.entity_ids)
    assert len(hallway.entities) == len(SNAPSHOT.entities_in(AreaId("hallway")))
    assert named.entity_ids == (Elm.garage_door, Elm.front_door)
    assert rack.entity_ids == (Elm.server_rack,)


def test_a_resolution_is_reported_as_a_status_and_a_count() -> None:
    telemetry = RecordingTelemetry()
    resolver = TargetResolver(FakeClock(), telemetry)

    resolver.resolve(TargetSelector(domain="light"), KITCHEN, SNAPSHOT)
    resolver.resolve(TargetSelector((ATTIC,)), KITCHEN, SNAPSHOT)

    matched, unknown = telemetry.events_named(LogEvent.RESOLVER_RESOLVED)
    assert matched.level is LogLevel.DEBUG
    assert matched.fields == {"status": ResolutionStatus.MATCHED, "matched": 3}
    assert unknown.fields == {"status": ResolutionStatus.UNKNOWN_ENTITY, "matched": 0}
    first, second = telemetry.spans_named(SpanName.RESOLVER_RESOLVE)
    assert first.attributes == {"status": ResolutionStatus.MATCHED, "matched": 3}
    assert second.attributes == {"status": ResolutionStatus.UNKNOWN_ENTITY, "matched": 0}
    assert first.finished
    durations = [m.value for m in telemetry.metrics if m.metric is MetricName.RESOLVER_DURATION]
    assert durations == [0.0, 0.0], "one observation each, on the clock that was handed in"


_AREAS = st.sampled_from([None, ALL_AREAS, "kitchen", "Living Room", "cellar", "", "  "])
_DOMAINS = st.sampled_from([None, "light", "LIGHT", "cover", "lock", "nothing", ""])
_NAMES = st.sampled_from([None, "Kitchen Ceiling", "kitchen  ceiling", "Front Door", "x", ""])
_IDS = st.lists(st.sampled_from([*sorted(SNAPSHOT.entities)[:20], ATTIC, CELLAR]), max_size=12).map(
    tuple
)
_CLIENTS = st.sampled_from([KITCHEN, LOUNGE, operator_client()])


@settings(max_examples=300, deadline=None, database=None)
@given(ids=_IDS, area=_AREAS, domain=_DOMAINS, name=_NAMES, client=_CLIENTS)
def test_resolve_is_pure_total_and_never_leaves_the_callers_room_unasked(
    ids: tuple[EntityId, ...],
    area: str | None,
    domain: str | None,
    name: str | None,
    client: Client,
) -> None:
    selector = TargetSelector(ids, area, domain, name)
    resolver = _resolver()

    result = resolver.resolve(selector, client, SNAPSHOT)

    assert result == resolver.resolve(selector, client, SNAPSHOT), "same question, same answer"
    assert (result.status is ResolutionStatus.MATCHED) == bool(result.entities)
    assert result.entity_ids == tuple(sorted(set(result.entity_ids)))
    assert all(SNAPSHOT.entity(entity.entity_id) is entity for entity in result.entities)
    if not ids and area is None:
        assert {entity.area_id for entity in result.entities} <= {client.area}
    if result.status is not ResolutionStatus.UNKNOWN_ENTITY:
        assert result.unknown_ids == ()
