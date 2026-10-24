"""The `location` use case: the owner's rounding and words, what cannot be read, what is audited.

What the real server answers, and that nothing else of the configuration leaves it, is in
tests/e2e/test_location.py. Elm Cottage's Home Assistant stands at made-up coordinates at sea, with
more decimals than any answer may carry.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    EntryPoint,
    EnvelopeStatus,
    LocationConfig,
    ReasonCode,
    ToolEnvelope,
)
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    HouseUnavailableError,
    LocationUseCase,
)
from haso_house.testing import (
    ELM_LOCATION,
    ELM_PLACE,
    FakeClock,
    HouseLocationReader,
    RecordingCallGuard,
    call_context,
    elm_cottage,
    kitchen_node,
)
from haso_house.usecases import LocationService


class Rig:
    def __init__(self, config: LocationConfig = ELM_LOCATION) -> None:
        self.clock = FakeClock()
        self.house = elm_cottage(self.clock)
        self.guard = RecordingCallGuard()
        self.reader = HouseLocationReader(self.house)
        self.service: LocationUseCase = LocationService(self.guard, self.reader, config, self.clock)

    async def ask(self) -> ToolEnvelope:
        # The adapter's tool name is NOT trusted: the use case fixes it itself.
        return await self.service.location(call_context(kitchen_node(), EntryPoint.FIND))


async def test_the_answer_is_the_owners_place_and_the_coordinates_as_finely_as_policy_says() -> (
    None
):
    answer = await Rig().ask()

    assert (answer.status, answer.say, answer.reason) == (EnvelopeStatus.OK, None, None)
    assert answer.detail == {
        "place": ELM_PLACE,
        "location_name": "Elm Cottage",
        "latitude": 49.99,
        "longitude": -12.35,
        "country": "GB",
        "time_zone": "Europe/London",
    }


@pytest.mark.parametrize(
    ("config", "kept"),
    [
        (LocationConfig(decimals=0), {"latitude": 50.0, "longitude": -12.0}),
        (LocationConfig(decimals=4), {"latitude": 49.9877, "longitude": -12.3457}),
    ],
    ids=["no decimals, and no place", "four decimals"],
)
async def test_a_house_that_says_less_gets_less_said(
    config: LocationConfig, kept: dict[str, float]
) -> None:
    answer = await Rig(config).ask()

    detail = dict(answer.detail or {})
    assert {key: detail[key] for key in kept} == kept
    assert "place" not in detail, "no place was written, and none is made up"


async def test_a_location_the_owner_moves_in_home_assistant_is_the_next_answer() -> None:
    rig = Rig()
    await rig.ask()
    rig.house.core_config["latitude"] = 50.123456

    moved = await rig.ask()

    assert dict(moved.detail or {})["latitude"] == 50.12, "nothing was cached"
    assert rig.reader.asked == 2


@pytest.mark.parametrize(
    "failure",
    [
        HouseUnavailableError("the link is down"),
        HaRequestTimeoutError("no answer in 5 s"),
        HaRequestFailedError("unauthorized"),
        HaRequestFailedError("undecodable_reply"),
    ],
    ids=["link down", "timed out", "refused", "no location in the reply"],
)
async def test_a_location_that_cannot_be_read_now_is_said_so_and_never_raised(
    failure: Exception,
) -> None:
    rig = Rig()
    rig.reader.failure = failure

    answer = await rig.ask()

    assert (answer.status, answer.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_UNAVAILABLE,
    )
    assert (answer.say, answer.detail) == ("The house isn't answering right now.", None)
    (concluded,) = rig.guard.concluded
    assert concluded.envelope is answer


async def test_every_call_is_admitted_as_location_and_concluded_once_with_no_words() -> None:
    rig = Rig()

    await rig.ask()
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)
    limited = await rig.ask()

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [EntryPoint.LOCATION] * 2
    assert [(c.ctx.tool, c.text, c.tainted) for c in rig.guard.concluded] == [
        (EntryPoint.LOCATION, None, None),
        (EntryPoint.LOCATION, None, None),
    ]
    assert limited is rig.guard.refusal
    assert rig.reader.asked == 1, "the refused call asked Home Assistant nothing"
