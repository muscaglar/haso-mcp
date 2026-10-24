"""Where the house is, asked of the real server: rounded coordinates out, and nothing else.

Elm Cottage's Home Assistant has its location set, as onboarding sets one, among the directories,
URLs and components of its configuration. policy.yaml has the `location` key: two decimals, and
the owner's own words for the place.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import AuditKind, ClientEntry, FetchLocation, LocationConfig, Scope
from haso_house.ports import HaRequestFailedError, LogEvent
from haso_house.testing import (
    ELM_PLACE,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    elm_policy,
)
from tests.e2e.harness import Cottage, act, edited_clients, open_cottage, turn

WHERE = {
    "place": ELM_PLACE,
    "location_name": "Elm Cottage",
    "latitude": 49.99,
    "longitude": -12.35,
    "country": "GB",
    "time_zone": "Europe/London",
}
NOT_NOW = ("unavailable", "house_unavailable")
NO_LOCATION = replace(elm_policy(), location=None)
KEPT_IN_THE_HOUSE = (
    b"/config", b"/media", b"elm-cottage.example", b"homeassistant.local", b"caldav", b"GBP",
    b"2026.10.1", b"49.987654", b"12.345678",
)  # fmt: skip
"""Of Elm Cottage's configuration, what is no rounded location: none of it may leave the server."""


async def _tools(cottage: Cottage, key: str = KITCHEN_NODE_KEY) -> list[str]:
    listed = await cottage.rpc(key, "tools/list", {})
    return [tool["name"] for tool in listed.result["tools"]]


def _asked(cottage: Cottage) -> list[FetchLocation]:
    return [request for request in cottage.link.asked if isinstance(request, FetchLocation)]


async def test_the_house_is_said_to_be_where_policy_lets_it_be_said_and_no_finer(
    cottage: Cottage,
) -> None:
    answer = await cottage.call(LOUNGE_NODE_KEY, "location", {})

    assert answer.envelope == {"contract": 1, "status": "ok", "detail": WHERE}  # no `say`
    assert len(_asked(cottage)) == 1
    assert cottage.link.service_calls == ()  # a read: nothing of the house was called
    for word in KEPT_IN_THE_HOUSE:
        assert word not in answer.body, word  # the WHOLE response


async def test_a_house_that_asks_for_no_decimals_and_writes_no_place_gets_just_that() -> None:
    coarse = replace(elm_policy(), location=LocationConfig(decimals=0))
    async with open_cottage(policy=coarse) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, "location", {})

        assert answer.detail == {k: v for k, v in WHERE.items() if k != "place"} | {
            "latitude": 50.0,
            "longitude": -12.0,
        }


async def test_the_trail_says_that_the_location_was_asked_for_and_neither_holds_any_of_it(
    cottage: Cottage,
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "location", {})

    (record,) = cottage.records(AuditKind.TOOL_CALL)
    wire = record.to_wire()
    assert (wire["tool"], wire["client_id"], wire["status"]) == ("location", "kitchen-node", "ok")
    assert "text" not in wire and "text_digest" not in wire
    on_record = json.dumps([r.to_wire() for r in cottage.audit.records])
    logged = json.dumps([event.fields for event in cottage.telemetry.events], default=str)
    for told in (on_record, logged):
        assert "49.9" not in told and "Elmford" not in told and "Elm Cottage" not in told


async def test_reading_where_the_house_is_taints_no_session(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "location", {})

    switched = await cottage.call(
        KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling])
    )

    assert switched.outcome == ("ok", None)
    assert cottage.telemetry.events_named(LogEvent.TAINT_RAISED) == []


async def test_a_tainted_session_may_still_ask_where_the_house_is(cottage: Cottage) -> None:
    # A read is never refused for taint, as `find` and `query` are not: it acts on nothing.
    answer = await cottage.call(
        KITCHEN_NODE_KEY, "location", {}, claims=turn(tainted=True, sources=["web_search"])
    )

    assert (answer.outcome, answer.detail) == (("ok", None), WHERE)


@pytest.mark.parametrize(
    "arguments",
    [{"decimals": 5}, {"place": "elsewhere"}, {"entity_id": "zone.home"}, {"area": "*"}],
)
async def test_nothing_is_accepted_as_an_argument(
    cottage: Cottage, arguments: dict[str, Any]
) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "location", arguments)

    assert answer.outcome == ("refused", "invalid_arguments")
    assert _asked(cottage) == []


# ------------------------------------------------------------- when it cannot be read now


def _no_location_set(house: FakeHouse) -> None:
    house.core_config = {
        key: value for key, value in house.core_config.items() if "itude" not in key
    }


@pytest.mark.parametrize(
    "trouble", ["refused", "no location in the reply", "never answers", "link down"]
)
async def test_a_location_that_cannot_be_read_now_is_said_so_and_never_an_error(
    trouble: str,
) -> None:
    async with open_cottage(_no_location_set if "reply" in trouble else None) as cottage:
        if trouble == "refused":
            cottage.link.fail_next(FetchLocation, HaRequestFailedError("unauthorized"))
        elif trouble == "never answers":
            cottage.link.hold(FetchLocation)
        elif trouble == "link down":
            cottage.link.disconnect()
        asked = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "location", {}))

        answer = await cottage.finish(asked, after_s=5.0)

        assert (answer.outcome, answer.error_code) == (NOT_NOW, None)
        assert answer.envelope["say"] == "The house isn't answering right now."
        assert "detail" not in answer.envelope


# ---------------------------------------------------------------- who may ask, and how often


async def test_the_tool_is_listed_with_the_policy_key_and_does_not_exist_without_it() -> None:
    async with open_cottage() as elm, open_cottage(policy=NO_LOCATION) as bare:
        with_location, without = await _tools(elm), await _tools(bare)
        asked = await bare.call(KITCHEN_NODE_KEY, "location", {})

        assert "location" in with_location
        assert without == [name for name in with_location if name != "location"]
        assert (asked.error_code, asked.envelope) == (-32602, {})  # as any unknown tool
        assert bare.records(AuditKind.TOOL_CALL) == []
        assert _asked(bare) == [], "a house that did not ask is asked nothing about where it is"


async def test_a_key_without_house_read_and_an_operator_key_have_no_location_tool() -> None:
    kitchen = next(e for e in edited_clients("x").entries if e.client.client_id == "kitchen-node")
    narrow = replace(kitchen.client, scopes=frozenset({Scope.HOUSE_ACT, Scope.NODE_SELF}))
    clients = edited_clients("kitchen-node", ClientEntry(narrow, kitchen.keys))
    async with open_cottage(clients=clients) as cottage:
        refused = await cottage.call(KITCHEN_NODE_KEY, "location", {})
        operator = await cottage.call(LAPTOP_KEY, "location", {})

        assert "location" not in await _tools(cottage)
        assert (refused.error_code, refused.envelope) == (-32602, {})
        assert operator.http_status == 403  # another kind of key: turned away at the mount
        assert _asked(cottage) == []


async def test_the_location_is_charged_to_the_read_bucket_like_any_query(cottage: Cottage) -> None:
    answers = [await cottage.call(KITCHEN_NODE_KEY, "location", {}) for _ in range(61)]
    query = await cottage.call(KITCHEN_NODE_KEY, "query", {"kind": "summary"})

    assert [a.outcome for a in answers[:60]] == [("ok", None)] * 60  # `read_per_minute` is 60
    assert answers[60].outcome == ("refused", "rate_limited")
    assert query.outcome == ("refused", "rate_limited")  # one bucket for every read
