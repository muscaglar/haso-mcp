"""A `VoiceHa` wired to Elm Cottage, with every collaborator within a test's reach."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from haso_house.domain.ha_requests import CallService
from haso_house.domain.ids import EntityId, HaConnectionId
from haso_house.domain.json_types import EMPTY_OBJECT
from haso_house.domain.never import NeverRules
from haso_house.domain.policy_rules import AuditedTargets, PolicyDocument
from haso_house.domain.readings import RecorderWindow
from haso_house.domain.services import ServiceCall
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ports.clock import Clock
from haso_house.testing.elm_cottage import elm_cottage, elm_policy
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_house import StaticHouseView

FIRST_CONNECTION = HaConnectionId("fake-connection-1")


@dataclass(slots=True)
class VoiceRig:
    """The facade under test and the doubles around it."""

    clock: FakeClock
    link: FakeHaLink
    view: StaticHouseView
    telemetry: RecordingTelemetry
    voice: VoiceHa

    @property
    def house(self) -> FakeHouse:
        """The in-memory house behind the link."""
        return self.link.house

    @property
    def sent(self) -> list[ServiceCall]:
        """The service calls that reached the link, in order."""
        return [request.call for request in self.link.asked if isinstance(request, CallService)]

    def resync(self) -> None:
        """Give the mirror a fresh picture of the house, as a registry reload would."""
        connection_id = self.link.connection_id or FIRST_CONNECTION
        self.view.replace(snapshot_of(self.house, self.clock, connection_id))

    def state(self, entity_id: EntityId) -> str:
        """The state the house itself holds for an entity."""
        state = self.house.state_of(entity_id)
        assert state is not None
        return state.state


def voice_rig(policy: PolicyDocument | None = None) -> VoiceRig:
    """Build Elm Cottage, a synced mirror of it, and a `VoiceHa` under `policy`.

    The NEVER list and the audited list are built from the policy document exactly as the
    composition root builds them, and the facade gets the clock, as it does in production.
    """
    document = policy if policy is not None else elm_policy()
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    view = StaticHouseView(snapshot_of(link.house, clock, FIRST_CONNECTION))
    telemetry = RecordingTelemetry()
    voice = VoiceHa(
        link,
        view,
        NeverRules.with_additions(document.never),
        AuditedTargets.of(document),
        telemetry,
        clock=clock,
    )
    return VoiceRig(clock, link, view, telemetry, voice)


def snapshot_of(house: FakeHouse, clock: Clock, connection_id: HaConnectionId) -> HouseSnapshot:
    """Freeze the house as it is now, as loaded over `connection_id`."""
    registries = house.registries()
    return HouseSnapshot.build(
        entities=registries.entities,
        areas=registries.areas,
        states=house.states(),
        synced_at=clock.now(),
        connection_id=connection_id,
    )


def forged_call(service: object, entity_ids: object, data: object = EMPTY_OBJECT) -> ServiceCall:
    """Build a `ServiceCall` WITHOUT running its invariants, as only a bug or an attacker would.

    The frozen table has no service for a lock or a switch, so an honest call on one cannot be
    written down at all. The facade must still refuse a dishonest one. The parts are stored
    exactly as given, whatever their type, because tidying them up is the facade's job.
    """
    call = object.__new__(ServiceCall)
    object.__setattr__(call, "service", service)
    object.__setattr__(call, "entity_ids", entity_ids)
    object.__setattr__(call, "data", data)
    return call


class Impostor(str):
    """A string whose TEXT is one thing while dictionaries and sets take it for another.

    `Impostor("light.front_door_release", looks_like="light.kitchen_ceiling")` finds the kitchen
    light in any lookup, and is written to the wire as the door release.
    """

    _looks_like: str

    def __new__(cls, text: str, looks_like: str) -> Impostor:
        """Create the string `text`, which hashes and compares as `looks_like`."""
        impostor = super().__new__(cls, text)
        impostor._looks_like = looks_like
        return impostor

    def __hash__(self) -> int:
        return hash(self._looks_like)

    def __eq__(self, other: object) -> bool:
        return self._looks_like == other


def last_hour(clock: Clock, *entity_ids: EntityId) -> RecorderWindow:
    """A recorder window over the hour that just passed."""
    return RecorderWindow(entity_ids, clock.now() - timedelta(hours=1), clock.now())
