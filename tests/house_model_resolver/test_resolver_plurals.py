"""A name said in the English plural or singular: exactly first, then by `singular_key`, both sides.

"Turn off the lounge lamps" for an entity called "Lounge Lamp" is how people talk. The resolver
finds it, but only when nothing is named exactly so, and finding is all it does.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    Area,
    AreaId,
    Entity,
    FindRequest,
    HaConnectionId,
    HouseSnapshot,
    Resolution,
    ResolutionStatus,
    TargetSelector,
)
from haso_house.resolver import TargetResolver
from haso_house.testing import (
    ELM_EPOCH,
    Elm,
    FakeClock,
    RecordingTelemetry,
    elm_snapshot,
    kitchen_node,
    make_entity,
)

SNAPSHOT = elm_snapshot(FakeClock())
KITCHEN = kitchen_node()
ROOMS = (
    Area(AreaId("kitchen"), "Kitchen"),
    Area(AreaId("lounge"), "Lounge", aliases=("living room",)),
    Area(AreaId("study"), "Study"),
)


def _resolver() -> TargetResolver:
    return TargetResolver(FakeClock(), RecordingTelemetry())


def _resolve(selector: TargetSelector, snapshot: HouseSnapshot = SNAPSHOT) -> Resolution:
    return _resolver().resolve(selector, KITCHEN, snapshot)


def _house(*entities: Entity) -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=entities,
        areas=ROOMS,
        states=(),
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("fake-connection-1"),
    )


def _found(query: str, house: HouseSnapshot) -> list[str]:
    result = _resolver().find(
        FindRequest(query=query), KITCHEN, tuple(house.entities.values()), house
    )
    return [hit.entity_id for hit in result.hits]


# ---------------------------------------------------------------- resolve


@pytest.mark.parametrize("said", ["Kitchen Ceilings", "kitchen  CEILINGS", "big lights"])
def test_a_name_said_in_the_plural_finds_the_entity_named_in_the_singular(said: str) -> None:
    house = _house(make_entity("light.kitchen_ceiling", area="kitchen", aliases=("Big Light",)))

    assert _resolve(TargetSelector(name=said), house).entity_ids == (Elm.kitchen_ceiling,)


def test_the_lounge_lamps_of_elm_cottage_are_its_lounge_lamp() -> None:
    result = _resolve(TargetSelector(area="lounge", name="Lounge Lamps"))

    assert (result.status, result.entity_ids) == (ResolutionStatus.MATCHED, (Elm.lounge_lamp,))


def test_a_name_said_in_the_singular_finds_the_entity_named_in_the_plural() -> None:
    blinds = make_entity("cover.study_blinds", area="study", name="Study Blinds")
    pictures = make_entity("light.study_pictures", area="study", aliases=("Picture Lights",))
    house = _house(blinds, pictures)

    in_the_study = TargetSelector(area="study", name="study blind")
    assert _resolve(in_the_study, house).entity_ids == (blinds.entity_id,)
    assert _resolve(TargetSelector(area="study", name="picture light"), house).entity_ids == (
        pictures.entity_id,
    )


def test_an_exact_name_wins_and_the_singular_key_is_then_not_used_at_all() -> None:
    lamp = make_entity("light.study_lamp", area="study", name="Desk Lamp")
    lamps = make_entity("light.study_lamps", area="study", name="Desk Lamps")
    house = _house(lamp, lamps)

    for said, meant in (("desk lamp", lamp), ("Desk Lamps", lamps)):
        result = _resolve(TargetSelector(area="study", name=said), house)
        assert result.entity_ids == (meant.entity_id,), said


def test_every_entity_the_singular_key_joins_is_returned() -> None:
    plug = make_entity("switch.study_heater", area="study", name="Heater")
    radiator = make_entity("climate.study_heater", area="study", aliases=("heater",))
    house = _house(plug, radiator, make_entity("light.study_desk", area="study"))

    result = _resolve(TargetSelector(area="study", name="heaters"), house)

    assert result.entity_ids == (radiator.entity_id, plug.entity_id), "both, never a guess"


def test_the_domain_narrows_before_exact_and_lenient_are_told_apart() -> None:
    switch = make_entity("switch.study_fans", area="study", name="Fans")
    fan = make_entity("fan.study_fan", area="study", name="Fan")
    house = _house(switch, fan)

    said_as_fans = TargetSelector(area="study", domain="fan", name="Fans")
    assert _resolve(said_as_fans, house).entity_ids == (fan.entity_id,)
    assert _resolve(TargetSelector(area="study", name="Fans"), house).entity_ids == (
        switch.entity_id,
    )


@pytest.mark.parametrize("said", ["what's on", "Statu", "Glas", "lights"])
def test_words_that_are_not_plurals_stay_strict(said: str) -> None:
    house = _house(
        make_entity("sensor.study_status", area="study", name="Status"),
        make_entity("light.study_glass", area="study", name="Glass"),
        make_entity("sensor.study_whats_on", area="study", name="What On"),
    )

    result = _resolve(TargetSelector(area="study", name=said), house)

    assert result.status is ResolutionStatus.NO_MATCH, said


def test_the_area_may_be_said_in_the_plural_too() -> None:
    result = _resolve(TargetSelector(area="Living Rooms", name="lounge lamps"))

    assert (result.area_id, result.entity_ids) == ("lounge", (Elm.lounge_lamp,))


@pytest.mark.parametrize(
    ("bare", "beside", "said"),
    [
        pytest.param(
            make_entity("light.kitchen_light", area="kitchen", name="Light"),
            make_entity("light.kitchen_under_cabinet", area="kitchen", name="Under Cabinet Lights"),
            "lights",
            id="a bare name beside a longer one",
        ),
        pytest.param(
            make_entity("light.kitchen_floor_lamp", area="kitchen", aliases=("Lamp",)),
            make_entity("light.kitchen_table_lamp", area="kitchen", name="Table Lamp"),
            "Lamps",
            id="a bare alias beside a longer name",
        ),
    ],
)
def test_a_one_word_plural_is_not_the_one_entity_named_so_beside_others_it_names(
    bare: Entity, beside: Entity, said: str
) -> None:
    house = _house(bare, beside)

    result = _resolve(TargetSelector(name=said), house)

    assert result.status is ResolutionStatus.NO_MATCH, "it may mean them all: never a part"
    assert _resolve(TargetSelector(name=said[:-1]), house).entity_ids == (bare.entity_id,)


# ---------------------------------------------------------------- find


def test_find_ranks_a_strict_match_above_a_lenient_one() -> None:
    strict = make_entity("light.lounge_lamps", area="lounge", name="Lounge Lamps")
    lenient = make_entity("light.lounge_reading", area="lounge", name="Lounge Lamp")
    longer = make_entity("light.lounge_lamps_left", area="lounge", name="Lounge Lamps Left")
    house = _house(lenient, longer, strict)

    assert _found("lounge lamps", house) == [strict.entity_id, longer.entity_id, lenient.entity_id]
    assert _found("lounge lamp", house)[0] == lenient.entity_id, "said so, it is the strict one"


def test_find_finds_by_the_singular_what_it_found_by_nothing_before() -> None:
    reading = make_entity("light.kitchen_reading", area="kitchen", name="Reading Light")
    house = _house(reading, make_entity("light.kitchen_ceiling", area="kitchen"))

    assert _found("reading lights", house) == [reading.entity_id]
    assert _found("kitchen lights", house) == ["light.kitchen_ceiling", reading.entity_id]
    assert _found("reading lamps", house) == []


def test_lenient_matches_rank_among_themselves_as_strict_ones_do() -> None:
    exact = make_entity("light.study_lamp", area="study", name="Lamp")
    prefixed = make_entity("light.study_lamp_shade", area="study", name="Lamp Shade")
    house = _house(exact, prefixed)

    assert _found("lamps", house) == [exact.entity_id, prefixed.entity_id]
    assert _found("lamp", house) == [exact.entity_id, prefixed.entity_id]


def test_every_strict_match_outranks_every_lenient_one() -> None:
    bare = make_entity("light.kitchen_light", area="kitchen", name="Light")
    longer = make_entity("light.kitchen_under_cabinet", area="kitchen", name="Under Cabinet Lights")
    house = _house(bare, longer)

    assert _found("lights", house) == [longer.entity_id, bare.entity_id], "said as it is written"
    result = _resolver().find(
        FindRequest(query="lights", limit=1), KITCHEN, tuple(house.entities.values()), house
    )
    assert [hit.entity_id for hit in result.hits] == [longer.entity_id]
