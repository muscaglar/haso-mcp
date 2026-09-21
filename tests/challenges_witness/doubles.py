"""The few doubles only these tests need; everything else comes from `haso_house.testing`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from haso_house.domain.clients import Client
from haso_house.domain.entities import EntityState
from haso_house.domain.evidence import Evidence, EvidenceKind
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.ha_link import Unsubscribe
from haso_house.ports.ha_roles import WitnessFeed
from haso_house.testing.fake_clock import FakeClock


class SteppedClock(FakeClock):
    """A fake clock whose WALL time can be stepped, as NTP steps a host with no real-time clock.

    Monotonic time and sleepers are untouched by a step: only `now()` jumps.
    """

    def __init__(self) -> None:
        super().__init__()
        self._step = timedelta()

    def now(self) -> datetime:
        return super().now() + self._step

    def step_wall_clock(self, seconds: float) -> None:
        """Jump the wall clock by `seconds`; negative steps it back."""
        self._step += timedelta(seconds=seconds)


class OfferOnlyInbox:
    """All the watcher may hold of the challenge ledger: `offer`, and nothing else."""

    def __init__(self) -> None:
        self.offered: list[Evidence] = []

    def offer(self, evidence: Evidence) -> bool:
        self.offered.append(evidence)
        return True


class BrokenSource:
    """A witness source with a bug: it raises on everything it is shown."""

    @property
    def kind(self) -> EvidenceKind:
        return EvidenceKind.ENTITY_EDGE

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        raise RuntimeError("a bug in a witness source")


class CountingFeed:
    """A `WitnessFeed` that knows how many listeners are subscribed through it right now."""

    def __init__(self, inner: WitnessFeed) -> None:
        self._inner = inner
        self.listeners = 0

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        stop = self._inner.watch(listener)
        self.listeners += 1

        def unsubscribe() -> None:
            self.listeners -= 1
            stop()

        return unsubscribe

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        return await self._inner.current_state(entity_id)
