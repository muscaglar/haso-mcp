"""The calendar source of the household mount: the `CalendarSource` port and its one real adapter.

To add another source (a CalDAV server read directly, say): implement `CalendarSource` in a copy
of this file and register it in `_wired` in src/haso_mcp/app/household.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from haso_house.domain import MAX_AGENDA_EVENTS, AgendaWindow, CalendarEvent, Entity, EntityRef
from haso_house.ha import HouseholdHa
from haso_house.ports import HouseUnavailableError, HouseView

CALENDAR_DOMAIN = "calendar"


@dataclass(frozen=True, slots=True)
class Agenda:
    """What a source read: the events, and what is missing from them.

    `unresolved`: how many listed calendars it could not find. `truncated`: there were more than
    `MAX_AGENDA_EVENTS`, and the latest are left out.
    """

    events: tuple[CalendarEvent, ...]
    unresolved: int = 0
    truncated: bool = False


class CalendarSource(Protocol):
    """Where `agenda` gets its events. Raises `HouseError` when the source cannot answer."""

    async def events(self, window: AgendaWindow) -> Agenda:
        """Return the events inside `window`, oldest first, at most `MAX_AGENDA_EVENTS`."""
        ...


def resolve_calendars(
    refs: Sequence[EntityRef], house: HouseView
) -> tuple[list[Entity], list[EntityRef]]:
    """The calendar entities the references name today, and the references that name none.

    Fails closed: a reference that resolves to nothing, to several entities or to an entity of
    another domain is not served. Raises `HouseNotSyncedError` before the first sync.
    """
    snapshot = house.snapshot()
    served: list[Entity] = []
    unresolved: list[EntityRef] = []
    for ref in refs:
        entity = snapshot.by_ref(ref)
        if entity is None or entity.domain != CALENDAR_DOMAIN:
            unresolved.append(ref)
        else:
            served.append(entity)
    return served, unresolved


class HaCalendarSource:
    """`CalendarSource` over Home Assistant: ONLY the calendars the owner listed, by reference."""

    def __init__(self, ha: HouseholdHa, house: HouseView, refs: Sequence[EntityRef]) -> None:
        self._ha = ha
        self._house = house
        self._refs = tuple(refs)

    async def events(self, window: AgendaWindow) -> Agenda:
        """Read every listed calendar that resolves, merge by start, and keep the first twenty.

        The calendars are read together, so the facade's one time limit bounds the whole call
        however many are listed; one that fails still fails the call.

        Raises:
            HouseUnavailableError: NO listed calendar resolves (an integration set up again gets
                new unique ids). "Nothing on today" would be a wrong answer, not an empty one.
        """
        served, unresolved = resolve_calendars(self._refs, self._house)
        if not served:
            raise HouseUnavailableError("no listed calendar resolves; run `haso-mcp lint`")
        reads = (self._ha.calendar_events(entity.entity_id, window) for entity in served)
        found = [event for events in await asyncio.gather(*reads) for event in events]
        found.sort(key=lambda event: _begins(event, window))
        kept = tuple(found[:MAX_AGENDA_EVENTS])
        return Agenda(kept, len(unresolved), truncated=len(found) > len(kept))


def _begins(event: CalendarEvent, window: AgendaWindow) -> datetime:
    """When an event starts, in UTC: each calendar writes its times in an offset of its own.

    A date is the start of that day in the window's zone, and so is a time with no offset. What
    is neither sorts first, where a cut cannot lose it.
    """
    try:
        at = datetime.fromisoformat(event.start)
        return (at if at.tzinfo else at.replace(tzinfo=window.start.tzinfo)).astimezone(UTC)
    except (ValueError, OverflowError):
        return window.start.astimezone(UTC)
