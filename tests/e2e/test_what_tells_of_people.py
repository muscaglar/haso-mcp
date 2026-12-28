"""What was said, and where people are, stands in ordinary sensors: who is served it, and who not.

The kitchen gets a phone that lies there (its address, its last notification, the room a Bluetooth
tracker has it in) and the last sentence that a voice assistant published, which its owner labelled.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import PRIVATE_LABEL, ClientsDocument, Entity
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    FakeHouse,
    client_entry,
    kitchen_node,
    make_entity,
)
from tests.e2e.harness import OPERATOR, Cottage, edited_clients, open_cottage

ADDRESS = make_entity("sensor.ana_phone_address", area="kitchen", platform="mobile_app")
NOTICE = make_entity("sensor.ana_phone_notification", area="kitchen", platform="mobile_app")
ROOM = make_entity("sensor.ana_phone_area", area="kitchen", platform="bermuda")
SAID = make_entity(
    "sensor.ana_last_heard", area="kitchen", platform="mqtt", labels=(PRIVATE_LABEL,)
)
TELLING = {
    ADDRESS: "12 Elm Lane",
    NOTICE: "Your code is 123456",
    ROOM: "Bedroom",
    SAID: "Remind me to call the doctor",
}


def a_phone_in_the_kitchen(house: FakeHouse) -> None:
    for entity, state in TELLING.items():
        house.add_entity(entity, state)


def pinning(*shared: Entity) -> ClientsDocument:
    """Clients.yaml with `shared` named in the kitchen node's own entry."""
    node = kitchen_node()
    refs = frozenset({*node.key_alone.shared, *(entity.ref for entity in shared)})
    named = replace(node, key_alone=replace(node.key_alone, shared=refs))
    return edited_clients("kitchen-node", client_entry(named, KITCHEN_NODE_KEY))


async def all_that_the_kitchen_hears(cottage: Cottage) -> str:
    """Every answer that could hold one of them, as one text."""
    ids = [entity.entity_id for entity in TELLING]
    questions = [
        ("find", {"query": "ana"}),
        ("query", {"kind": "state", "domain": "sensor"}),
        ("query", {"kind": "state", "entity_ids": ids[:1]}),
        ("query", {"kind": "when_was", "entity_ids": ids[2:3], "state": "Bedroom"}),
        ("query", {"kind": "last_changed", "entity_ids": ids[3:]}),
    ]
    answers = [await cottage.call(KITCHEN_NODE_KEY, tool, asked) for tool, asked in questions]
    answers += [
        await cottage.read(KITCHEN_NODE_KEY, document)
        for document in ("house://map/self", "house://vocabulary")
    ]
    return b"".join(answer.body for answer in answers).decode()


async def test_a_room_s_key_is_not_told_of_a_person_by_what_lies_in_the_room() -> None:
    async with open_cottage(a_phone_in_the_kitchen) as cottage:
        heard = await all_that_the_kitchen_hears(cottage)

        assert "Kitchen Temperature" in heard, "the kitchen's own sensors are read as ever"
        for entity, state in TELLING.items():
            assert entity.name not in heard
            assert entity.entity_id not in heard
            assert state not in heard


async def test_what_its_entry_names_a_room_s_key_is_told_and_nothing_beside_it() -> None:
    async with open_cottage(a_phone_in_the_kitchen) as cottage:
        await cottage.edit_clients(pinning(SAID, ROOM))

        found = await cottage.call(KITCHEN_NODE_KEY, "find", {"query": "ana"})

        states = {row["entity_id"]: row["state"] for row in found.detail["entities"]}
        assert states == {SAID.entity_id: TELLING[SAID], ROOM.entity_id: TELLING[ROOM]}


@pytest.mark.parametrize("entity", TELLING, ids=lambda entity: entity.entity_id)
async def test_an_operator_is_served_what_it_is_and_never_what_it_says(entity: Entity) -> None:
    async with open_cottage(a_phone_in_the_kitchen) as cottage:
        asked = {"entity_ids": [entity.entity_id], "period_hours": 168}
        shown = await cottage.call(
            LAPTOP_KEY, "entity_get", {"entity_id": entity.entity_id}, mount=OPERATOR
        )
        past = [
            await cottage.call(LAPTOP_KEY, tool, asked, mount=OPERATOR)
            for tool in ("history", "logbook")
        ]

        assert (shown.outcome, set(shown.detail)) == (("ok", None), {"entity"})
        assert [answer.outcome for answer in past] == [("refused", "invalid_arguments")] * 2
        assert TELLING[entity].encode() not in shown.body
