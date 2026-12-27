"""Which time zone, and which language, the composition gives the spoken forms of every read.

policy.yaml's `spoken.timezone` wins; without it the weather's zone, which the owner wrote for the
same house; with neither none, so that no time is said in a zone nobody chose.
"""

from __future__ import annotations

from dataclasses import replace
from zoneinfo import ZoneInfo

from haso_house.domain import SPOKEN_OFF, WORDINGS, SpokenConfig, SpokenLanguage
from haso_house.testing import ELM_WEATHER, elm_policy
from haso_mcp.app.reads import wire_spoken

BRITISH = WORDINGS[SpokenLanguage.EN_GB]


def test_the_zone_written_under_spoken_wins_over_the_weathers() -> None:
    policy = replace(elm_policy(), spoken=SpokenConfig(timezone="Pacific/Auckland"))

    spoken = wire_spoken(policy)

    assert (spoken.wording, spoken.zone) == (BRITISH, ZoneInfo("Pacific/Auckland"))


def test_without_a_zone_of_its_own_the_weathers_zone_is_the_houses() -> None:
    policy = replace(elm_policy(), spoken=SpokenConfig())
    weather = replace(policy, weather=replace(ELM_WEATHER, timezone="America/New_York"))

    assert wire_spoken(weather).zone == ZoneInfo("America/New_York")


def test_with_neither_zone_numbers_are_said_and_no_time_is() -> None:
    policy = replace(elm_policy(), spoken=SpokenConfig(), weather=None, routines=())

    spoken = wire_spoken(policy)

    assert (spoken.wording, spoken.zone) == (BRITISH, None)


def test_language_none_switches_every_spoken_form_off() -> None:
    policy = replace(elm_policy(), spoken=SpokenConfig(language=None), routines=())

    assert wire_spoken(policy) == SPOKEN_OFF
