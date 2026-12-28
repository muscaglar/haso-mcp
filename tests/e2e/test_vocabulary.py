"""`house://vocabulary` through the real server: the names a node's key may say, in their order.

The real policy engine decides what a key may read, and the real executor writes the trail the
vocabulary counts in. What the order and the phrase rule are in every corner:
tests/usecases_reads_node/test_vocabulary.py. The request docs/RUNBOOK.md section 12 tells an owner
to send is sent here as it is printed there.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from haso_house.domain import (
    AuditKind,
    ClientId,
    EntryPoint,
    EnvelopeStatus,
    FetchRegistries,
    ReasonCode,
)
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, Elm
from tests.e2e.harness import Answer, Cottage, act, open_cottage, restarted

VOCABULARY = "house://vocabulary"
UNKNOWN_RESOURCE = {"code": -32602, "message": "Unknown resource"}

KITCHEN_HEARS = [
    "Kitchen", "Lounge", "living room", "Hallway", "goodnight", "welcome home",
    "restart home assistant", "fountain off",
    "Hallway Ceiling", "Hallway Porch", "Kitchen Ceiling", "Kitchen Counter", "Kitchen Table",
    "Lounge Ceiling", "Lounge Lamp", "Lounge Shelf", "Lounge Thermostat", "Lounge Blind",
    "Kitchen Speaker", "Lounge Speaker", "Lounge Tv", "Kitchen Cooking", "Lounge Movie",
    "Downstairs",
    "Kitchen Counter Power", "Kitchen Temperature", "Lounge Lamp Power",
    "Kitchen Confirm Button", "Kitchen Counter Status", "Lounge Confirm Button",
]  # fmt: skip
"""Its room, the rooms of its witness scope, the routines, then what it may read, by domain.

Not the study or the bedroom, which no scope of the key covers; not the lock, the siren, the
firmware updates or the restart buttons, which are NEVER; not the garage door, the weather or the
text helper, which stand in no area; not the scripts, which are said as their routines."""

LOUNGE_HEARS = [
    "Lounge", "living room", "goodnight", "welcome home", "restart home assistant",
    "fountain off",
    "Lounge Ceiling", "Lounge Lamp", "Lounge Shelf", "Lounge Thermostat", "Lounge Blind",
    "Lounge Speaker", "Lounge Tv", "Lounge Movie", "Lounge Lamp Power", "Lounge Confirm Button",
]  # fmt: skip


def lines_of(answer: Answer) -> list[str]:
    """The phrases of one served read, checked to travel as ONE plain text item."""
    (content,) = answer.result["contents"]
    assert (content["uri"], content["mimeType"]) == (VOCABULARY, "text/plain")
    return content["text"].split("\n")


async def test_a_node_reads_the_names_its_key_may_read_its_own_room_first(
    cottage: Cottage,
) -> None:
    kitchen = await cottage.read(KITCHEN_NODE_KEY, VOCABULARY)
    lounge = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)

    assert lines_of(kitchen) == KITCHEN_HEARS
    assert lines_of(lounge) == LOUNGE_HEARS
    assert [
        (record.tool, record.status, record.client_id, record.text)
        for record in cottage.records(AuditKind.TOOL_CALL)
    ] == [
        (EntryPoint.RESOURCE_CONTEXT, EnvelopeStatus.OK, ClientId("kitchen-node"), None),
        (EntryPoint.RESOURCE_CONTEXT, EnvelopeStatus.OK, ClientId("lounge-node"), None),
    ]


async def test_what_a_node_switched_comes_after_its_room_in_its_own_list_only(
    cottage: Cottage,
) -> None:
    lamp_on = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", ids=[Elm.lounge_lamp]))
    uncounted = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)
    await cottage.clock.advance(600)  # the next count of the trail

    lounge = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)
    kitchen = await cottage.read(KITCHEN_NODE_KEY, VOCABULARY)

    assert lamp_on.outcome == ("ok", None)
    assert lines_of(uncounted) == LOUNGE_HEARS, "a read counts nothing, and waits for no count"
    assert lines_of(lounge)[:4] == ["Lounge", "living room", "Lounge Lamp", "goodnight"]
    assert lines_of(kitchen) == KITCHEN_HEARS, "what one node did moves nothing in another's list"


async def test_after_a_restart_the_first_read_is_ordered_by_what_the_node_ran_before() -> None:
    async with open_cottage() as before:
        lamp_on = await before.call(LOUNGE_NODE_KEY, "act", act("turn_on", ids=[Elm.lounge_lamp]))

    async with restarted(before) as cottage:  # every node reconnects, and reads at once
        lounge = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)

    assert lamp_on.outcome == ("ok", None)
    assert lines_of(lounge)[:3] == ["Lounge", "living room", "Lounge Lamp"], "counted at start-up"


async def test_a_new_alias_is_refused_while_the_mirror_loads_it_then_named(
    cottage: Cottage,
) -> None:
    lamp = next(e for e in cottage.house.registries().entities if e.entity_id == Elm.lounge_lamp)
    cottage.link.hold(FetchRegistries)  # the reload is under way, and slow
    cottage.house.update_entity(replace(lamp, aliases=("reading lamp",)))
    await cottage.clock.advance(5.0)

    loading = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)
    cottage.link.release(FetchRegistries)
    await cottage.clock.settle()
    loaded = await cottage.read(LOUNGE_NODE_KEY, VOCABULARY)

    assert loading.message["error"] == UNKNOWN_RESOURCE, "never an empty list in its place"
    first, _ = cottage.records(AuditKind.TOOL_CALL)
    assert (first.status, first.reason) == (
        EnvelopeStatus.UNAVAILABLE,
        ReasonCode.HOUSE_NOT_SYNCED,
    )
    said = lines_of(loaded)
    assert said[said.index("Lounge Lamp") + 1] == "reading lamp"


RUNBOOK = Path(__file__).resolve().parents[2] / "docs" / "RUNBOOK.md"


def runbook_command() -> str:
    """The `curl` command of docs/RUNBOOK.md section 12, from its URL to the end of its pipe."""
    section = RUNBOOK.read_text(encoding="utf-8").split("\n## 12. ", 1)[1].split("\n## ", 1)[0]
    return section.split("curl -s ", 1)[1].split("\n```", 1)[0]


async def test_the_runbooks_request_reads_what_a_node_is_given(cottage: Cottage) -> None:
    command = runbook_command()
    url = re.match(r"http://127\.0\.0\.1:8765(/\S+)", command)
    body = re.search(r"-d '([^']*)'", command)
    headers = dict(re.findall(r"-H '([^:']+): ([^']*)'", command))

    assert url is not None and body is not None
    assert '-H @"$HOME/kitchen-node.header"' in command, "the key is read from a file, never typed"
    # What the header file holds is what `cottage.http` sends: the node's key as its bearer.
    async with cottage.http(LOUNGE_NODE_KEY) as http:
        response = await http.post(url[1], content=body[1], headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json", "jq reads JSON, not a stream"
    (content,) = response.json()["result"]["contents"]
    assert ".result.contents[0].text" in command.split("| jq", 1)[1]
    assert content["text"].split("\n") == LOUNGE_HEARS
