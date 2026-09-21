"""What every fast-path test stands on: Elm Cottage behind a fake link, and a planner over it."""

from __future__ import annotations

from dataclasses import dataclass

from haso_house.domain import (
    Client,
    EntityId,
    FastPathMiss,
    FastPathPlan,
    HaConnectionId,
    HouseSnapshot,
    Recognition,
    RecognitionSource,
)
from haso_house.fast_path import FastPathPlanner, Recogniser
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    RecordingTelemetry,
    UncheckedHa,
    elm_cottage,
    kitchen_node,
)

LANGUAGE = "en-GB"
TWELVE_WORDS = "please would you kindly turn on the big ceiling light right now"
THIRTEEN_WORDS = TWELVE_WORDS + " thanks"
STUDY_HATCH = EntityId("cover.study_hatch")
"""A cover of Elm Cottage that cannot be set to a position."""
NOT_SYNCED_YET = EntityId("light.added_since_the_last_sync")
"""A light Home Assistant already matches and the snapshot does not hold yet."""


def heard(intent: str, *candidates: EntityId, **slots: str) -> Recognition:
    """A built-in intent match, as Home Assistant would report it."""
    return Recognition(RecognitionSource.BUILTIN, intent, slots, candidates)


@dataclass(slots=True)
class Rig:
    """The planner under test with everything around it faked."""

    clock: FakeClock
    link: FakeHaLink
    telemetry: RecordingTelemetry
    planner: FastPathPlanner

    def teach(self, text: str, recognition: Recognition, *, area_less: bool = False) -> None:
        """Script what the house's recogniser answers for `text`."""
        self.link.house.script_sentence(text, recognition, needs_area_context=area_less)

    def snapshot(self) -> HouseSnapshot:
        """The house as it is right now, as the registry mirror would hold it."""
        registries = self.link.house.registries()
        return HouseSnapshot.build(
            entities=registries.entities,
            areas=registries.areas,
            states=self.link.house.states(),
            synced_at=self.clock.now(),
            connection_id=HaConnectionId("fake-connection-1"),
        )

    async def plan(
        self,
        text: str,
        client: Client | None = None,
        snapshot: HouseSnapshot | None = None,
        language: str = LANGUAGE,
    ) -> FastPathPlan | FastPathMiss:
        """Plan `text` for the kitchen node, on the current house, unless told otherwise."""
        return await self.planner.plan(
            text, language, client or kitchen_node(), snapshot or self.snapshot()
        )


def build_rig() -> Rig:
    """Elm Cottage, connected, with a strict telemetry recorder."""
    clock = FakeClock()
    link = FakeHaLink(elm_cottage(clock), clock)
    telemetry = RecordingTelemetry()
    planner = FastPathPlanner(Recogniser(UncheckedHa(link)), telemetry)
    return Rig(clock, link, telemetry, planner)


def planned(result: FastPathPlan | FastPathMiss) -> FastPathPlan:
    """Assert that the fast path produced a plan, and return it."""
    assert isinstance(result, FastPathPlan), result
    return result


def missed(result: FastPathPlan | FastPathMiss) -> FastPathMiss:
    """Assert that the fast path missed, and return the miss."""
    assert isinstance(result, FastPathMiss), result
    return result


def entity_ids(plan: FastPathPlan) -> list[str]:
    """The entity ids a plan names, in order."""
    return [entity.entity_id for entity in plan.entities]
