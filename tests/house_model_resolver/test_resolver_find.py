"""`TargetResolver.find`: it searches what it is handed, and nothing else."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    MAX_FIND_LIMIT,
    Area,
    AreaId,
    Entity,
    FindRequest,
    FindResult,
    HaConnectionId,
    HouseSnapshot,
)
from haso_house.resolver import FILLER_WORDS, TargetResolver
from haso_house.testing import (
    ELM_EPOCH,
    Elm,
    FakeClock,
    RecordingTelemetry,
    elm_snapshot,
    kitchen_node,
    lounge_node,
    make_entity,
)

SNAPSHOT = elm_snapshot(FakeClock())
EVERYTHING = tuple(SNAPSHOT.entities.values())
KITCHEN = kitchen_node()
ROOMS = (
    Area(AreaId("kitchen"), "Kitchen"),
    Area(AreaId("lounge"), "Lounge", aliases=("living room",)),
    Area(AreaId("study"), "Study"),
)


def _find(
    request: FindRequest, searchable: tuple[Entity, ...], snapshot: HouseSnapshot = SNAPSHOT
) -> FindResult:
    return TargetResolver(FakeClock(), RecordingTelemetry()).find(
        request, KITCHEN, searchable, snapshot
    )


def _house(*entities: Entity) -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=entities,
        areas=ROOMS,
        states=(),
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("fake-connection-1"),
    )


def _ids(result: FindResult) -> list[str]:
    return [hit.entity_id for hit in result.hits]


def test_a_readable_match_is_never_pushed_out_by_entities_that_were_not_handed_in() -> None:
    readable = make_entity("light.kitchen_reading_lamp", area="kitchen")
    better_but_unreadable = [
        make_entity(f"light.study_lamp_{number}", area="study", name="Lamp")
        for number in range(MAX_FIND_LIMIT)
    ]
    house = _house(readable, *better_but_unreadable)

    handed_everything = _find(FindRequest(query="lamp"), tuple(house.entities.values()), house)
    handed_the_readable = _find(FindRequest(query="lamp"), (readable,), house)

    assert readable not in handed_everything.hits, "eight exact matches do outrank it"
    assert handed_everything.total == MAX_FIND_LIMIT + 1
    assert handed_the_readable.hits == (readable,)
    assert handed_the_readable.total == 1, "the total counts only what was handed in"
    assert not handed_the_readable.truncated


def test_the_result_is_cut_to_the_limit_and_says_how_many_there_were() -> None:
    lights = _find(FindRequest(domain="light", limit=5), EVERYTHING)

    assert len(lights.hits) == 5
    assert lights.total == 14
    assert lights.truncated
    assert len(_find(FindRequest(domain="light"), EVERYTHING).hits) == MAX_FIND_LIMIT


def test_better_matches_come_first() -> None:
    house = _house(
        make_entity("light.a_words", area="study", name="Reading Light", aliases=("desk glow",)),
        make_entity("light.b_within", area="study", name="Old Desk Lamp"),
        make_entity("light.c_prefix", area="study", name="Desk Lamp Left"),
        make_entity("light.d_exact", area="study", name="Spot", aliases=("Desk Lamp",)),
        make_entity("light.e_other", area="study", name="Ceiling"),
    )

    result = _find(FindRequest(query="Desk  LAMP"), tuple(house.entities.values()), house)
    spread = _find(FindRequest(query="glow reading"), tuple(house.entities.values()), house)

    assert _ids(result) == ["light.d_exact", "light.c_prefix", "light.b_within"]
    assert _ids(spread) == ["light.a_words"], "every word is there, in any order"


def test_the_words_of_a_query_may_be_the_room_or_the_kind_of_thing() -> None:
    assert _ids(_find(FindRequest(query="living room light"), EVERYTHING)) == [
        "light.lounge_ceiling",
        "light.lounge_lamp",
        "light.lounge_shelf",
    ]
    assert _ids(_find(FindRequest(query="kitchen media player"), EVERYTHING)) == [
        Elm.kitchen_speaker
    ]
    assert _find(FindRequest(query="kitchen sauna"), EVERYTHING).total == 0


ADDRESSED = _house(
    make_entity("sensor.speaker_ip_address", area=None, name="Speaker IP Address"),
    make_entity("sensor.speaker_version", area=None, name="Speaker Version"),
    make_entity("light.over_the_door", area="study", name="Light Over The Door"),
    make_entity("light.study_ceiling", area="study", name="Ceiling"),
)


@pytest.mark.parametrize("word", sorted(FILLER_WORDS))
def test_a_filler_word_is_left_out_of_the_words_a_search_must_find(word: str) -> None:
    found = _find(
        FindRequest(query=f"{word} IP address"), tuple(ADDRESSED.entities.values()), ADDRESSED
    )

    assert _ids(found) == ["sensor.speaker_ip_address"]


def test_your_ip_address_finds_the_ip_address_and_every_other_word_still_counts() -> None:
    everything = tuple(ADDRESSED.entities.values())

    assert _ids(_find(FindRequest(query="your IP address"), everything, ADDRESSED)) == [
        "sensor.speaker_ip_address"
    ]
    assert _find(FindRequest(query="your MAC address"), everything, ADDRESSED).total == 0


def test_a_name_that_holds_a_filler_word_still_matches_as_it_was_said() -> None:
    everything = tuple(ADDRESSED.entities.values())

    assert _ids(_find(FindRequest(query="light over the door"), everything, ADDRESSED)) == [
        "light.over_the_door"
    ]
    assert _ids(_find(FindRequest(query="the door"), everything, ADDRESSED)) == [
        "light.over_the_door"
    ]


def test_a_query_of_nothing_but_filler_words_is_looked_for_whole() -> None:
    found = _find(FindRequest(query="the"), tuple(ADDRESSED.entities.values()), ADDRESSED)

    assert _ids(found) == ["light.over_the_door"], "not everything, as an empty query would be"


def test_equal_matches_list_the_callers_own_room_first() -> None:
    resolver = TargetResolver(FakeClock(), RecordingTelemetry())
    request = FindRequest(query="ceiling", limit=3)

    from_kitchen = resolver.find(request, KITCHEN, EVERYTHING, SNAPSHOT)
    from_lounge = resolver.find(request, lounge_node(), EVERYTHING, SNAPSHOT)

    assert _ids(from_kitchen) == [
        "light.kitchen_ceiling",
        "light.bedroom_ceiling",
        "light.hallway_ceiling",
    ]
    assert _ids(from_lounge)[0] == "light.lounge_ceiling"
    assert from_kitchen.total == from_lounge.total == 5


def test_no_query_lists_whatever_was_handed_in() -> None:
    kitchen = SNAPSHOT.entities_in(AreaId("kitchen"))

    assert len(kitchen) > MAX_FIND_LIMIT, "a real room: every device brings its siblings"
    for nothing_asked in (FindRequest(), FindRequest(query="   ")):
        found = _find(nothing_asked, kitchen)
        assert (found.hits, found.total) == (kitchen[:MAX_FIND_LIMIT], len(kitchen))


def test_the_area_narrows_by_id_name_or_alias_and_an_absent_one_does_not_narrow() -> None:
    lounge = SNAPSHOT.entities_in(AreaId("lounge"))

    for said in ("lounge", "Lounge", "LIVING room"):
        assert _find(FindRequest(area=said), EVERYTHING).hits == lounge[:MAX_FIND_LIMIT], said
        assert _find(FindRequest(area=said), EVERYTHING).total == len(lounge)
    assert _find(FindRequest(area="cellar"), EVERYTHING).total == 0
    assert _find(FindRequest(), EVERYTHING).total == len(EVERYTHING), "not the caller's room"
    assert _find(FindRequest(area="*"), EVERYTHING).total == len(EVERYTHING)


def test_a_search_in_a_room_is_not_widened_by_the_old_id_of_a_renamed_one() -> None:
    guest_bed = make_entity("light.guest_bed", area="study")
    desk = make_entity("light.desk", area="study_2")
    house = HouseSnapshot.build(
        entities=(guest_bed, desk),
        areas=(Area(AreaId("study"), "Guest Room"), Area(AreaId("study_2"), "Study")),
        states=(),
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("fake-connection-1"),
    )

    in_the_study = _find(FindRequest(area="study"), (guest_bed, desk), house)
    by_id = _find(FindRequest(area="study_2"), (guest_bed, desk), house)
    described = _find(FindRequest(query="study light"), (guest_bed, desk), house)

    assert in_the_study.hits == (desk,), "the room CALLED the study, not the one whose id says so"
    assert by_id.hits == (desk,), "an id still works when nothing is called that"
    assert described.hits == (desk,), "a search goes by what rooms are called"


def test_the_domain_narrows_in_any_case() -> None:
    covers = _find(FindRequest(domain="Cover"), EVERYTHING)

    assert {hit.domain for hit in covers.hits} == {"cover"}
    assert covers.total == 3


_QUERIES = st.sampled_from([None, "", "lamp", "CEILING", "living room light", "front door", "zz"])
_AREAS = st.sampled_from([None, "*", "kitchen", "Living Room", "cellar", ""])
_DOMAINS = st.sampled_from([None, "light", "LOCK", "nothing"])
_HANDED_IN = st.lists(st.sampled_from(EVERYTHING), max_size=20, unique=True).map(tuple)


@settings(max_examples=300, deadline=None, database=None)
@given(
    query=_QUERIES,
    area=_AREAS,
    domain=_DOMAINS,
    limit=st.integers(1, MAX_FIND_LIMIT),
    handed_in=_HANDED_IN,
)
def test_find_is_pure_total_and_stays_inside_what_it_was_handed(
    query: str | None,
    area: str | None,
    domain: str | None,
    limit: int,
    handed_in: tuple[Entity, ...],
) -> None:
    request = FindRequest(query, area, domain, limit)
    before = tuple(handed_in)

    result = _find(request, handed_in)

    assert result == _find(request, handed_in), "same question, same answer"
    assert handed_in == before, "what was handed in is left as it was"
    assert set(result.hits) <= set(handed_in)
    assert len(result.hits) == min(limit, result.total)
    assert result.total <= len(handed_in)
    assert len(set(result.hits)) == len(result.hits)
