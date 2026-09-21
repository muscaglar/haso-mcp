"""Test doubles for the two read-side ports of the actuation path: the mirror and the resolver."""

from __future__ import annotations

from collections.abc import Sequence

from haso_house.domain.actions import TargetSelector
from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity
from haso_house.domain.ids import AreaId
from haso_house.domain.resolution import FindRequest, FindResult, Resolution, ResolutionStatus
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import HouseNotSyncedError


class StaticHouseView:
    """A `HouseView` that serves whatever snapshot the test hands it; None means "not synced".

    Attributes:
        taken: How many snapshots were handed out, to assert that a confirmation took a NEW one.
    """

    def __init__(self, snapshot: HouseSnapshot | None) -> None:
        self._snapshot = snapshot
        self.taken = 0

    @property
    def is_synced(self) -> bool:
        """True while a snapshot is set."""
        return self._snapshot is not None

    def snapshot(self) -> HouseSnapshot:
        """Return the current snapshot, or raise as an unsynced mirror does."""
        if self._snapshot is None:
            raise HouseNotSyncedError("the static house view has no snapshot")
        self.taken += 1
        return self._snapshot

    def replace(self, snapshot: HouseSnapshot | None) -> None:
        """Swap the snapshot, as a resync would (None: the link went down)."""
        self._snapshot = snapshot


class SimpleLookup:
    """A `TargetLookup` without any language: explicit ids, exact area ids, exact names.

    Enough for the tests of whatever USES a resolver. It follows the port's rules (an absent area
    is the caller's own, `*` is the whole house, nothing is ever truncated) but knows no aliases
    and no fuzzy matching; those are the real resolver's job and are tested there.
    """

    def resolve(
        self, selector: TargetSelector, client: Client, snapshot: HouseSnapshot
    ) -> Resolution:
        """Resolve explicit ids, or every entity of an area that fits domain and name."""
        if selector.is_empty:
            return Resolution(ResolutionStatus.EMPTY_SELECTOR)
        if selector.entity_ids:
            unknown = tuple(i for i in selector.entity_ids if snapshot.entity(i) is None)
            if unknown:
                return Resolution(ResolutionStatus.UNKNOWN_ENTITY, unknown_ids=unknown)
            return Resolution(
                ResolutionStatus.MATCHED, tuple(snapshot.entities[i] for i in selector.entity_ids)
            )
        area_id = client.area if selector.area is None else AreaId(selector.area)
        if not selector.is_whole_house and area_id not in snapshot.areas:
            return Resolution(ResolutionStatus.UNKNOWN_AREA)
        pool = (
            sorted(snapshot.entities.values(), key=lambda entity: entity.entity_id)
            if selector.is_whole_house
            else snapshot.entities_in(AreaId(str(area_id)))
        )
        found = tuple(e for e in pool if _fits(e, selector.domain, selector.name))
        status = ResolutionStatus.MATCHED if found else ResolutionStatus.NO_MATCH
        return Resolution(status, found, None if selector.is_whole_house else area_id)

    def find(
        self,
        request: FindRequest,
        client: Client,
        searchable: Sequence[Entity],
        snapshot: HouseSnapshot,
    ) -> FindResult:
        """Match `query` as a substring of the name, among `searchable` only; cut to the limit."""
        del client, snapshot
        words = (request.query or "").lower()
        hits = [
            entity
            for entity in searchable
            if words in entity.name.lower()
            and request.domain in (None, entity.domain)
            and request.area in (None, entity.area_id)
        ]
        return FindResult(tuple(hits[: request.limit]), len(hits))


def _fits(entity: Entity, domain: str | None, name: str | None) -> bool:
    return domain in (None, entity.domain) and (name is None or name.lower() == entity.name.lower())
