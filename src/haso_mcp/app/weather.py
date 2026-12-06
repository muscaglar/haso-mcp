"""The weather read's one place in the composition: built ONLY when policy.yaml names an entity.

With no `weather` key there is no facade, no use case and no route, so the tool is not listed.
"""

from __future__ import annotations

from haso_house import ha, usecases
from haso_house.domain import PolicyDocument, SpokenForms
from haso_house.ports import CallGuard, Clock, HaLink, HouseView, WeatherUseCase


def wire_weather(
    policy: PolicyDocument,
    link: HaLink,
    house: HouseView,
    guard: CallGuard,
    clock: Clock,
    spoken: SpokenForms,
) -> WeatherUseCase | None:
    """Return the `weather` use case over its own read facade, or None when nothing is named.

    The facade is given the policy's reference and nothing else: a caller picks a forecast kind.
    `spoken` words its numbers and times, in the zone `wire_spoken` chose.
    """
    if policy.weather is None:
        return None
    reader = ha.WeatherHa(link, house, policy.weather.entity)
    return usecases.WeatherService(guard, house, reader, policy.weather, clock, spoken=spoken)
