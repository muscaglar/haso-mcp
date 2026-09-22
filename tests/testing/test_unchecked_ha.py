"""The witness feed's promise, held against `UncheckedHa` AND the real `WitnessHa` facade.

`UncheckedHa` stands in for the four Home Assistant facades and passes everything through; the
feed is the one role with a rule of its own: state changes only, never the link's ups and downs.
"""

from __future__ import annotations

import pytest

from haso_house.domain import StateChanged
from haso_house.ha import WitnessHa
from haso_house.ports import WitnessFeed
from haso_house.testing import Elm, FakeClock, FakeHaLink, UncheckedHa, elm_cottage


@pytest.mark.parametrize("facade", [UncheckedHa, WitnessHa], ids=["double", "real"])
async def test_the_witness_feed_sees_state_changes_only_and_can_ask_for_one_state(
    facade: type[UncheckedHa | WitnessHa],
) -> None:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    feed: WitnessFeed = facade(link)
    seen: list[StateChanged] = []
    stop = feed.watch(seen.append)

    link.house.press(Elm.kitchen_button)
    link.disconnect()
    link.reconnect()
    stop()
    link.house.release(Elm.kitchen_button)

    assert [(event.entity_id, event.new_state and event.new_state.state) for event in seen] == [
        (Elm.kitchen_button, "on")
    ], "neither the link going down and up, nor anything after the feed was stopped"
    state = await feed.current_state(Elm.kitchen_button)
    assert state is not None
    assert state.state == "off", "asked of the house now, not remembered from the last event"
