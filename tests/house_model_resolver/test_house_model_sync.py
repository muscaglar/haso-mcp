"""The mirror keeps in step with the house: full loads, reconnects, renames and state changes."""

from __future__ import annotations

from haso_house.domain.actions import TargetSelector
from haso_house.domain.evidence import EventOrigin
from haso_house.domain.ha_requests import FetchRegistries, FetchStates, HaRequest
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.domain.resolution import ResolutionStatus
from haso_house.house_model import REGISTRY_QUIET_S, HouseModel
from haso_house.ports.telemetry_events import LogEvent
from haso_house.resolver import TargetResolver
from haso_house.testing.elm_cottage import Elm, kitchen_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.recording_telemetry import RecordingTelemetry
from tests.house_model_resolver.mirror_runner import MirrorRunner
from tests.house_model_resolver.tapped_link import TappedLink

PENDANT = EntityId("light.kitchen_pendant")
FULL_LOAD = [FetchRegistries(), FetchStates()]


async def test_the_first_load_mirrors_registries_and_states(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)

    snapshot = model.snapshot()

    assert link.asked == FULL_LOAD, "a link that is already up is loaded without waiting for news"
    assert set(snapshot.entities.values()) == set(house.registries().entities)
    assert set(snapshot.areas) == {"hallway", "kitchen", "lounge", "study", "bedroom"}
    assert snapshot.state(Elm.front_door) == house.state_of(Elm.front_door)
    assert snapshot.synced_at == clock.now()
    assert (snapshot.connection_id, snapshot.generation) == ("fake-connection-1", 1)


async def test_a_link_that_is_down_at_the_start_is_loaded_when_it_comes_up(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = FakeHaLink(house, clock, connected=False)
    model = HouseModel(link, clock, telemetry)
    await runner.start(model)
    assert link.asked == [], "nothing is asked of a link that is down"
    assert telemetry.events == [], "and waiting for it is not a failure"

    link.reconnect()
    await clock.settle()

    assert model.snapshot().connection_id == link.connection_id


async def test_a_reconnect_yields_the_new_connection_id_and_the_next_generation(
    model: HouseModel, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    await runner.start(model)
    before = model.snapshot()

    link.disconnect()
    await clock.advance(30)
    new_connection = link.reconnect()
    await clock.settle()

    after = model.snapshot()
    assert before.connection_id != new_connection
    assert (after.connection_id, after.generation) == (new_connection, before.generation + 1)
    assert after.synced_at == clock.now()
    assert link.asked == FULL_LOAD * 2


async def test_after_a_rename_the_new_id_resolves_and_the_old_one_does_not(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    resolver = TargetResolver(clock, RecordingTelemetry())
    await runner.start(model)
    old_picture = model.snapshot()

    house.rename(Elm.kitchen_ceiling, PENDANT)
    await clock.advance(REGISTRY_QUIET_S)

    picture = model.snapshot()
    assert link.asked == FULL_LOAD * 2, "a registry change is a full reload"
    assert picture.generation == old_picture.generation + 1
    renamed = resolver.resolve(TargetSelector((PENDANT,)), kitchen_node(), picture)
    gone = resolver.resolve(TargetSelector((Elm.kitchen_ceiling,)), kitchen_node(), picture)
    assert renamed.entity_ids == (PENDANT,)
    assert (gone.status, gone.unknown_ids) == (
        ResolutionStatus.UNKNOWN_ENTITY,
        (Elm.kitchen_ceiling,),
    )
    assert picture.state(PENDANT) is not None
    assert old_picture.entity(Elm.kitchen_ceiling) is not None, "a handed-out picture never moves"


async def test_a_state_change_updates_the_mirror_without_reloading_registries(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, runner: MirrorRunner
) -> None:
    await runner.start(model)
    before = model.snapshot()

    house.set_state(Elm.kitchen_ceiling, "on", brightness=180)

    after = model.snapshot()
    state = after.state(Elm.kitchen_ceiling)
    assert state is not None
    assert (state.state, state.attributes["brightness"]) == ("on", 180)
    assert link.asked == FULL_LOAD, "nothing was asked again"
    assert after.entities is before.entities, "the registries are shared, not reloaded"
    assert (after.generation, after.synced_at) == (before.generation, before.synced_at)


async def test_snapshots_already_handed_out_are_unchanged(
    model: HouseModel, house: FakeHouse, runner: MirrorRunner
) -> None:
    await runner.start(model)
    handed_out = model.snapshot()
    off = handed_out.state(Elm.kitchen_ceiling)

    house.set_state(Elm.kitchen_ceiling, "on")
    house.set_state(Elm.lounge_lamp, "on")

    assert handed_out.state(Elm.kitchen_ceiling) is off
    assert off is not None
    assert off.state == "off"
    assert model.snapshot() is not handed_out


async def test_an_entity_that_disappears_loses_its_state_in_the_next_snapshot_only(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = TappedLink(FakeHaLink(house, clock))
    model = HouseModel(link, clock, telemetry)
    await runner.start(model)
    before = model.snapshot()
    last_state = before.state(Elm.kitchen_temperature)

    link.deliver(
        StateChanged(Elm.kitchen_temperature, last_state, None, clock.now(), EventOrigin.LOCAL)
    )

    assert model.snapshot().state(Elm.kitchen_temperature) is None
    assert model.snapshot().state(Elm.kitchen_ceiling) is not None
    assert before.state(Elm.kitchen_temperature) is last_state


async def test_a_state_change_that_overtakes_the_reply_to_a_load_is_not_lost(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = TappedLink(FakeHaLink(house, clock))
    model = HouseModel(link, clock, telemetry)

    def switch_on_behind_the_reply(request: HaRequest[object]) -> None:
        if isinstance(request, FetchStates):  # the reply already says "off"
            house.set_state(Elm.kitchen_ceiling, "on")

    link.after_reply = switch_on_behind_the_reply

    await runner.start(model)

    state = model.snapshot().state(Elm.kitchen_ceiling)
    assert state is not None
    assert state.state == "on"


async def test_state_changes_that_overtake_a_reply_are_all_applied_and_in_the_order_they_came(
    house: FakeHouse, clock: FakeClock, telemetry: RecordingTelemetry, runner: MirrorRunner
) -> None:
    link = TappedLink(FakeHaLink(house, clock))
    model = HouseModel(link, clock, telemetry)

    def flick_the_lights_behind_the_reply(request: HaRequest[object]) -> None:
        if isinstance(request, FetchStates):  # the reply says both are "off"
            house.set_state(Elm.kitchen_ceiling, "on")
            house.set_state(Elm.lounge_lamp, "on")
            house.set_state(Elm.kitchen_ceiling, "off")

    link.after_reply = flick_the_lights_behind_the_reply

    await runner.start(model)

    snapshot = model.snapshot()
    ceiling, lamp = snapshot.state(Elm.kitchen_ceiling), snapshot.state(Elm.lounge_lamp)
    assert ceiling is not None
    assert lamp is not None
    assert ceiling.state == "off", "on, then off: the last word counts"
    assert lamp.state == "on", "every change that came is applied, not only the first or the last"


async def test_state_changes_are_ignored_while_there_is_nothing_to_update(
    model: HouseModel, house: FakeHouse, link: FakeHaLink, clock: FakeClock, runner: MirrorRunner
) -> None:
    link.fail_next(FetchRegistries, TimeoutError())
    await runner.start(model)

    house.set_state(Elm.kitchen_ceiling, "on")

    assert not model.is_synced
    link.reconnect()
    await clock.settle()
    state = model.snapshot().state(Elm.kitchen_ceiling)
    assert state is not None
    assert state.state == "on", "the next full load brings the change in"


async def test_a_load_asked_for_just_before_the_link_dropped_is_not_attempted(
    model: HouseModel,
    link: FakeHaLink,
    clock: FakeClock,
    telemetry: RecordingTelemetry,
    runner: MirrorRunner,
) -> None:
    await runner.start(model)

    link.house.rename(Elm.kitchen_ceiling, PENDANT)
    link.disconnect()
    await clock.advance(REGISTRY_QUIET_S)

    assert link.asked == FULL_LOAD, "no request is sent into a dead link"
    assert telemetry.events_named(LogEvent.HOUSE_SYNC_FAILED) == []
    link.reconnect()
    await clock.settle()
    assert model.snapshot().entity(PENDANT) is not None
