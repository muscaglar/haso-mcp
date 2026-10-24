"""The location read's one place in the composition: built ONLY when policy.yaml has the key.

With no `location` key there is no facade, no use case and no route, so the tool is not listed
and the server asks Home Assistant nothing about where the house is.
"""

from __future__ import annotations

from haso_house import ha, usecases
from haso_house.domain import PolicyDocument
from haso_house.ports import CallGuard, Clock, HaLink, LocationUseCase


def wire_location(
    policy: PolicyDocument, link: HaLink, guard: CallGuard, clock: Clock
) -> LocationUseCase | None:
    """Return the `location` use case over its own read facade, or None when it is not asked for."""
    if policy.location is None:
        return None
    return usecases.LocationService(guard, ha.LocationHa(link), policy.location, clock)
