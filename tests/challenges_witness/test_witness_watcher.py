"""The witness watcher: it feeds the sources, offers what comes back, and cleans up after itself."""

from __future__ import annotations

import asyncio
import typing

from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.ha_requests import FetchState
from haso_house.domain.ids import EntityId
from haso_house.ports.challenges import EvidenceInbox
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_challenge_ledger import ScriptedWitnessSource
from haso_house.witness import WitnessWatcher
from tests.challenges_witness.doubles import CountingFeed, OfferOnlyInbox
from tests.challenges_witness.stage import kitchen, press_seen, running, watch_over

BUTTON = Elm.kitchen_button


def test_its_constructor_takes_an_evidence_inbox_and_not_a_ledger() -> None:
    hints = typing.get_type_hints(WitnessWatcher.__init__)

    assert hints["inbox"] is EvidenceInbox


async def test_every_state_change_is_shown_to_every_source_and_what_comes_back_is_offered() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()
    first_press = press_seen(room.clock.now())
    second_press = press_seen(room.clock.now())
    one = ScriptedWitnessSource(None, first_press)
    other = ScriptedWitnessSource(None, second_press)

    async with running(watch_over(room, inbox, sources=[one, other])):
        light = room.house.set_state(Elm.kitchen_ceiling, "on")
        press = room.house.press(BUTTON)
        await room.clock.settle()

    assert one.examined == [light, press]
    assert other.examined == [light, press]
    assert inbox.offered == [first_press, second_press]


async def test_a_genuine_press_reaches_the_inbox_through_the_real_witness() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox)):
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()

    assert [evidence.entity_id for evidence in inbox.offered] == [BUTTON]


async def test_each_event_is_judged_on_a_fresh_snapshot_so_a_rename_counts_at_once() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()
    watch = watch_over(room, inbox)
    renamed = EntityId("binary_sensor.kitchen_knob")

    async with running(watch):
        room.house.rename(BUTTON, renamed)
        watch.resync()
        await room.let_the_button_settle()
        room.house.press(renamed)
        await room.clock.settle()

    assert [evidence.entity_id for evidence in inbox.offered] == [renamed]


async def test_each_event_is_judged_against_the_current_clients_so_a_reload_counts_at_once() -> (
    None
):
    room = kitchen()
    inbox = OfferOnlyInbox()
    watch = watch_over(room, inbox)

    async with running(watch):
        watch.directory.replace(ClientsDocument(4, ()))
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()

    assert not inbox.offered, "the kitchen node was removed, so its button is nobody's pin"


async def test_cancelling_run_unsubscribes_and_leaves_nothing_behind() -> None:
    room = kitchen()
    feed = CountingFeed(room.feed)
    source = ScriptedWitnessSource()
    watch = watch_over(room, OfferOnlyInbox(), sources=[source], feed=feed)

    async with running(watch):
        assert feed.listeners == 1

    assert feed.listeners == 0
    room.house.press(BUTTON)
    await room.clock.settle()
    assert not source.examined
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_cancelling_run_in_the_middle_of_an_examination_cleans_up_too() -> None:
    room = kitchen()
    feed = CountingFeed(room.feed)
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox, feed=feed)):
        await room.let_the_button_settle()
        room.link.hold(FetchState)
        room.house.press(BUTTON)
        await room.clock.settle()
        assert room.clock.sleepers == 1, "the live-state check is waiting for Home Assistant"

    assert feed.listeners == 0
    assert room.clock.sleepers == 0
    assert not inbox.offered
    assert asyncio.all_tasks() == {asyncio.current_task()}
