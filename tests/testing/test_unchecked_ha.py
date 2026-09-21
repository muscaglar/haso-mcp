"""`UncheckedHa` must fit every role port, so that their consumers can be tested against it."""

from __future__ import annotations

from datetime import timedelta

from haso_house.domain.house_events import StateChanged
from haso_house.domain.readings import RecorderWindow
from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.ha_roles import (
    DiagnosticsReader,
    RecorderReader,
    SentenceRecogniser,
    ServiceCaller,
    WitnessFeed,
)
from haso_house.testing.elm_cottage import Elm, elm_cottage
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.unchecked_ha import UncheckedHa


def _ha() -> tuple[UncheckedHa, FakeHaLink, FakeClock]:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    return UncheckedHa(link), link, clock


def test_it_fits_every_role_port() -> None:
    ha = _ha()[0]
    caller: ServiceCaller = ha
    recogniser: SentenceRecogniser = ha
    recorder: RecorderReader = ha
    diagnostics: DiagnosticsReader = ha
    feed: WitnessFeed = ha

    assert all((caller, recogniser, recorder, diagnostics, feed))


async def test_it_passes_a_service_call_straight_through_without_any_check() -> None:
    ha, link, _ = _ha()
    unlock_nothing = ServiceCall(HouseService.COVER_OPEN, (Elm.garage_door,))

    await ha.call_service(unlock_nothing)

    assert link.service_calls == (unlock_nothing,), "which is why it must never reach production"


async def test_it_reads_the_recorder_and_the_system_log() -> None:
    ha, link, clock = _ha()
    link.house.recorder.log_problem(clock.now(), "components.demo", "something broke")
    window = RecorderWindow(
        (Elm.kitchen_temperature,), clock.now() - timedelta(hours=1), clock.now()
    )

    assert len(await ha.history(window)) == 1
    assert (await ha.statistics(window))[0].maximum == 20.5
    assert len(await ha.logbook(window)) == 1
    assert (await ha.system_log())[0].message == "something broke"


async def test_it_recognises_through_the_link() -> None:
    ha, link, _ = _ha()
    link.house.script_sentence(
        "kitchen lights on", Recognition(RecognitionSource.BUILTIN, "HassTurnOn")
    )

    assert (await ha.recognise("kitchen lights on", "en-GB")).matched
    assert set(link.timeouts) == {5.0}


async def test_it_passes_the_anchor_device_on_to_the_recogniser() -> None:
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    ha = UncheckedHa(link, timeout_s=3.0)
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn")
    link.house.script_sentence("turn on the lights", heard, needs_area_context=True)

    assert not (await ha.recognise("turn on the lights", "en-GB")).matched
    assert (await ha.recognise("turn on the lights", "en-GB", "device-kitchen-speaker")).matched
    assert link.timeouts == [3.0, 3.0]


async def test_the_witness_feed_sees_state_changes_only_and_can_ask_for_one_state() -> None:
    ha, link, _ = _ha()
    seen: list[StateChanged] = []
    stop = ha.watch(seen.append)

    link.house.press(Elm.kitchen_button)
    link.disconnect()
    link.reconnect()
    stop()
    link.house.release(Elm.kitchen_button)

    assert len(seen) == 1
    assert seen[0].entity_id == Elm.kitchen_button
    state = await ha.current_state(Elm.kitchen_button)
    assert state is not None
    assert state.state == "off"
