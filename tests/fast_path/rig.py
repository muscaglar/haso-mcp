"""What every fast-path test stands on: Elm Cottage behind a fake link, and a planner over it."""

from __future__ import annotations

from dataclasses import dataclass, replace

from haso_house.domain.clients import Client
from haso_house.domain.ids import EntityId, HaConnectionId
from haso_house.domain.recognition import (
    FastPathMiss,
    FastPathPlan,
    Recognition,
    RecognitionSource,
)
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.fast_path.planner import FastPathPlanner
from haso_house.fast_path.recogniser import Recogniser
from haso_house.testing.elm_cottage import elm_cottage, kitchen_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.unchecked_ha import UncheckedHa

LANGUAGE = "en-GB"
TWELVE_WORDS = "please would you kindly turn on the big ceiling light right now"
THIRTEEN_WORDS = TWELVE_WORDS + " thanks"


def heard(intent: str, *candidates: EntityId, **slots: str) -> Recognition:
    """A built-in intent match, as Home Assistant would report it."""
    return Recognition(RecognitionSource.BUILTIN, intent, slots, candidates)


@dataclass(slots=True)
class Rig:
    """The planner under test with everything around it faked."""

    clock: FakeClock
    link: FakeHaLink
    telemetry: RecordingTelemetry
    recogniser: Recogniser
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

    def grant(self, entity_id: EntityId, features: int) -> None:
        """Replace the feature mask of one entity of the house."""
        entities = self.link.house.registries().entities
        (entity,) = (entity for entity in entities if entity.entity_id == entity_id)
        self.link.house.update_entity(replace(entity, supported_features=features))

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
    recogniser = Recogniser(UncheckedHa(link), telemetry)
    return Rig(clock, link, telemetry, recogniser, FastPathPlanner(recogniser, telemetry))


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
