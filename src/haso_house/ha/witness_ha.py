"""WitnessHa: the role the witness watcher gets. It observes, and it can do nothing else.

Confirmation evidence is something the server sees for itself through Home Assistant: a state
change with the origin Home Assistant reported, checked against the entity's live state. This
facade offers exactly those two things. It has no method that changes the house and never names
the request that does, so the component that decides whether a button was pressed has no way of
pressing one.
"""

from __future__ import annotations

from collections.abc import Callable

from haso_house.domain.entities import EntityState
from haso_house.domain.ha_requests import FetchState
from haso_house.domain.house_events import HouseEvent, StateChanged
from haso_house.domain.ids import EntityId
from haso_house.ports.ha_link import HaLink, Unsubscribe


class WitnessHa:
    """`WitnessFeed` over the one `HaLink`.

    Args:
        link: The one connection to Home Assistant.
        read_timeout_s: How long the link may wait for the live state of one entity. Short,
            because a person is standing at the button while the challenge's deadline runs.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 3.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Forward every state change, with its origin, to `listener`; return how to stop.

        Registry changes and the link going up or down are not evidence and are not forwarded.
        The listener runs inside the connection's receive path: it must be quick and must not
        raise. The subscription survives reconnects, as the link's own does.
        """

        def forward_state_changes(event: HouseEvent) -> None:
            if isinstance(event, StateChanged):
                listener(event)

        return self._link.listen(forward_state_changes)

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask Home Assistant, not the mirror, for one entity's state right now.

        Returns None when Home Assistant has no such entity.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the read budget.
        """
        return await self._link.ask(FetchState(entity_id), timeout_s=self._read_timeout_s)
