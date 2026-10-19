"""`house://vocabulary` through the real server: the names a node's key may say, in their order.

The real policy engine decides what a key may read, and the real executor writes the trail the
vocabulary counts in. What the order and the phrase rule are in every corner:
tests/usecases_reads_node/test_vocabulary.py.
"""

from __future__ import annotations

from dataclasses import replace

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
    "Hallway Ceiling", "Hallway Porch", "Kitchen Ceiling", "Kitchen Counter", "Kitchen Table",
    "Lounge Ceiling", "Lounge Lamp", "Lounge Shelf", "Lounge Thermostat", "Lounge Blind",
    "Kitchen Speaker", "Lounge Tv", "Kitchen Cooking", "Lounge Movie", "Downstairs",
    "Kitchen Counter Power", "Kitchen Temperature", "Lounge Lamp Power",
    "Kitchen Confirm Button", "Kitchen Counter Status", "Lounge Confirm Button",
]  # fmt: skip
"""Its room, the rooms of its witness scope, the routines, then what it may read, by domain.

Not the study or the bedroom, which no scope of the key covers; not the lock, the siren, the
firmware updates or the restart buttons, which are NEVER; not the garage door, the weather or the
text helper, which stand in no area; not the scripts, which are said as their routines."""

LOUNGE_HEARS = [
    "Lounge", "living room", "goodnight", "welcome home", "Lounge Ceiling", "Lounge Lamp",
    "Lounge Shelf", "Lounge Thermostat", "Lounge Blind", "Lounge Tv", "Lounge Movie",
    "Lounge Lamp Power", "Lounge Confirm Button",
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
