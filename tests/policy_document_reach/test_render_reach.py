"""The rendering of a reach list: the text a person reviews and a golden file pins."""

from __future__ import annotations

from haso_house.domain.decisions import ReachEntry, VerdictRule
from haso_house.domain.ids import ClientId, EntityId, RoutineId
from haso_house.domain.services import HouseService
from haso_house.policy.reach import render_reach

KITCHEN = ClientId("kitchen-node")
LOUNGE = ClientId("lounge-node")
AREA = VerdictRule.KEY_ALONE_AREA

ENTRIES = (
    ReachEntry(
        LOUNGE,
        EntityId("climate.lounge"),
        HouseService.CLIMATE_SET_TEMPERATURE,
        AREA,
        bounds="16..21, 23 when stated",
    ),
    ReachEntry(
        KITCHEN,
        EntityId("script.goodnight"),
        HouseService.SCRIPT_TURN_ON,
        VerdictRule.KEY_ALONE_ROUTINE,
        routine=RoutineId("goodnight"),
    ),
    ReachEntry(KITCHEN, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_ON, AREA),
    ReachEntry(KITCHEN, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_OFF, AREA),
    ReachEntry(
        KITCHEN,
        EntityId("light.hallway_ceiling"),
        HouseService.LIGHT_TURN_ON,
        VerdictRule.KEY_ALONE_SHARED,
    ),
    ReachEntry(
        KITCHEN,
        EntityId("media_player.radio"),
        HouseService.MEDIA_VOLUME_SET,
        AREA,
        bounds="0..40, 60 when stated",
    ),
    ReachEntry(KITCHEN, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_ON, AREA),
)

RENDERED = """\
kitchen-node light.hallway_ceiling light.turn_on key_alone_shared
kitchen-node light.kitchen_ceiling light.turn_off key_alone_area
kitchen-node light.kitchen_ceiling light.turn_on key_alone_area
kitchen-node media_player.radio media_player.volume_set key_alone_area [0..40, 60 when stated]
kitchen-node script.goodnight script.turn_on key_alone_routine via goodnight
lounge-node climate.lounge climate.set_temperature key_alone_area [16..21, 23 when stated]
"""


def test_a_hand_written_list_renders_sorted_one_line_per_entry_and_each_entry_once() -> None:
    assert render_reach(ENTRIES) == RENDERED


def test_the_rendering_does_not_depend_on_the_order_the_entries_arrive_in() -> None:
    assert render_reach(ENTRIES[::-1]) == RENDERED
    assert render_reach(ENTRIES[3:] + ENTRIES[:3]) == RENDERED


def test_every_line_stands_on_its_own_so_one_key_can_be_picked_out() -> None:
    lines = render_reach(ENTRIES).splitlines()

    assert [line.split(" ")[0] for line in lines] == ["kitchen-node"] * 5 + ["lounge-node"]


def test_a_key_with_no_reach_renders_as_nothing_at_all() -> None:
    assert render_reach(()) == ""


def test_entries_that_differ_only_in_bounds_or_routine_are_both_kept_in_a_fixed_order() -> None:
    speaker = EntityId("media_player.radio")
    loud = ReachEntry(KITCHEN, speaker, HouseService.MEDIA_VOLUME_SET, AREA, bounds="0..60")
    quiet = ReachEntry(KITCHEN, speaker, HouseService.MEDIA_VOLUME_SET, AREA, bounds="0..40")

    assert render_reach((loud, quiet)) == render_reach((quiet, loud))
    assert render_reach((loud, quiet)).splitlines() == [
        "kitchen-node media_player.radio media_player.volume_set key_alone_area [0..40]",
        "kitchen-node media_player.radio media_player.volume_set key_alone_area [0..60]",
    ]
