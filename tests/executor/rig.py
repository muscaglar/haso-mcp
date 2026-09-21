"""The executor on a bench: its doubles wired together, a scriptable caller, and action builders."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from haso_house.domain.approved import ApprovalMinter, ApprovalSeal, ApprovedAction
from haso_house.domain.evidence import EventOrigin, Evidence, EvidenceKind
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.ids import ClientId, EntityId
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.tiers import Tier
from haso_house.executor import Executor
from haso_house.ports.ha_roles import ServiceCaller
from haso_house.testing.builders import approval_authority, approved_action
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm, elm_cottage
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.unchecked_ha import UncheckedHa

KITCHEN_LIGHTS = (
    Elm.kitchen_ceiling,
    EntityId("light.kitchen_counter"),
    EntityId("light.kitchen_table"),
)
TWELVE_LIGHTS = (
    *KITCHEN_LIGHTS,
    Elm.hallway_ceiling,
    EntityId("light.hallway_porch"),
    EntityId("light.lounge_ceiling"),
    Elm.lounge_lamp,
    EntityId("light.lounge_shelf"),
    EntityId("light.study_ceiling"),
    EntityId("light.study_desk"),
    EntityId("light.bedroom_ceiling"),
    EntityId("light.bedroom_lamp"),
)
ATTIC = EntityId("light.attic")
"""A light Elm Cottage does not have: the in-memory house answers `not_found` for it."""

BUTTON_PRESS = Evidence(
    kind=EvidenceKind.ENTITY_EDGE,
    client_id=ClientId("kitchen-node"),
    witness=KITCHEN_BUTTON,
    entity_id=Elm.kitchen_button,
    observed_at=ELM_EPOCH,
    origin=EventOrigin.LOCAL,
)


class AnErrorWhoseClassNameIsFarTooLongToBeWrittenIntoALogFieldAsATokenError(Exception):
    """Its class name has more than the 64 characters a telemetry token may hold."""


def lights_on(*entity_ids: EntityId) -> tuple[ServiceCall, ...]:
    """One `light.turn_on` call that targets all of `entity_ids`."""
    return (ServiceCall(HouseService.LIGHT_TURN_ON, entity_ids),)


def witnessed(minter: ApprovalMinter, *entity_ids: EntityId) -> ApprovedAction:
    """A WITNESS approval, which is what more than six entities need."""
    return approved_action(minter, lights_on(*entity_ids), tier=Tier.WITNESS, proof=BUTTON_PRESS)


class StubCaller:
    """A `ServiceCaller` a test scripts per entity: an error to raise, or virtual seconds to take.

    Attributes:
        started: The entity of every call that reached the caller, in order.
        finished: The entities whose call returned normally, in order.
        cancelled: The entities whose call was cancelled while it waited.
        peak: The most calls that were ever in flight at once.
    """

    def __init__(
        self,
        clock: FakeClock,
        *,
        errors: Mapping[EntityId, BaseException] | None = None,
        seconds: Mapping[EntityId, float] | None = None,
        every_call_takes: float = 0.0,
    ) -> None:
        self._clock = clock
        self._errors = dict(errors or {})
        self._seconds = dict(seconds or {})
        self._every_call_takes = every_call_takes
        self._in_flight = 0
        self.started: list[EntityId] = []
        self.finished: list[EntityId] = []
        self.cancelled: list[EntityId] = []
        self.peak = 0

    async def call_service(self, call: ServiceCall) -> None:
        """Take as long as scripted, then raise the scripted error or return."""
        (entity_id,) = call.entity_ids
        self.started.append(entity_id)
        self._in_flight += 1
        self.peak = max(self.peak, self._in_flight)
        try:
            await self._clock.sleep(self._seconds.get(entity_id, self._every_call_takes))
        except asyncio.CancelledError:
            self.cancelled.append(entity_id)
            raise
        finally:
            self._in_flight -= 1
        if entity_id in self._errors:
            raise self._errors[entity_id]
        self.finished.append(entity_id)


@dataclass(slots=True)
class Bench:
    """An executor with every collaborator a test may want to look at."""

    executor: Executor
    seal: ApprovalSeal
    minter: ApprovalMinter
    clock: FakeClock
    link: FakeHaLink
    audit: InMemoryAuditSink
    telemetry: RecordingTelemetry

    def state_of(self, entity_id: EntityId) -> str:
        """The state the in-memory house holds for one of its entities."""
        state = self.link.house.state_of(entity_id)
        assert state is not None, f"Elm Cottage has no {entity_id}"
        return state.state

    async def running(self, action: ApprovedAction) -> asyncio.Task[ExecutionReport]:
        """Start `execute` as the task of a caller that may hang up, and let it get going."""
        caller = asyncio.ensure_future(self.executor.execute(action))
        await self.clock.settle()
        return caller


def bench(
    caller: ServiceCaller | None = None,
    *,
    clock: FakeClock | None = None,
    link_timeout_s: float = 5.0,
    call_timeout_s: float = 5.0,
    replay_window_s: float = 60.0,
    max_concurrent: int = 4,
) -> Bench:
    """Build an executor over Elm Cottage, or over `caller` when the test scripts its own.

    A scripted caller that sleeps needs the bench's clock: create the clock first and pass both.
    The three limits are the executor's own keywords; `link_timeout_s` is the facade's.
    """
    clock = clock if clock is not None else FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    seal, minter = approval_authority()
    audit = InMemoryAuditSink()
    telemetry = RecordingTelemetry()
    executor = Executor(
        caller if caller is not None else UncheckedHa(link, timeout_s=link_timeout_s),
        seal,
        audit,
        clock,
        telemetry,
        call_timeout_s=call_timeout_s,
        replay_window_s=replay_window_s,
        max_concurrent=max_concurrent,
    )
    return Bench(executor, seal, minter, clock, link, audit, telemetry)


def report_of(running: asyncio.Task[ExecutionReport]) -> ExecutionReport:
    """The report of a run that must be over by now. Fails, rather than hangs, when it is not."""
    assert running.done(), "the run is still going"
    return running.result()


def other_tasks() -> set[asyncio.Task[object]]:
    """Every task that is still alive, apart from the test's own."""
    return {task for task in asyncio.all_tasks() if task is not asyncio.current_task()}
