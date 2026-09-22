"""The most ordinary sentence in an ordinary room: "turn off the lounge lights", to its speaker.

At home a room's lights are bulbs AND the groups made of those bulbs. Elm Cottage's lounge is
furnished that way here: nine bulbs, two groups that hold them between them, two more lamps.
Thirteen entities resolve; eleven lights would be switched, and eleven is what is counted. With
the default caps that still asks for a witness, which a speaker with no confirm button can never
give; the owner who raises `key_alone_max_entities` gets the room on the key alone, and every
other rule is as it was.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    ClientEntry,
    ClientsDocument,
    EntityId,
    EntityLimits,
    PolicyDocument,
    Recognition,
    RecognitionSource,
    Tier,
)
from haso_house.ports import LogEvent
from haso_house.testing import LOUNGE_NODE_KEY, FakeHouse, elm_clients, elm_policy, make_entity
from tests.e2e.harness import Cottage, act, open_cottage

SENTENCE = "turn off the lounge lights"
BULBS = [EntityId(f"light.lounge_{name}") for name in ("ceiling", "lamp", "shelf")] + [
    EntityId(f"light.lounge_spot_{number}") for number in range(1, 7)
]
LEFT, RIGHT = EntityId("light.lounge_left"), EntityId("light.lounge_right")
BESIDE = [EntityId("light.lounge_reading"), EntityId("light.lounge_window")]
ROOM = sorted([*BULBS, LEFT, RIGHT, *BESIDE])
"""Thirteen entities, as the room resolves."""
LIGHTS = sorted([*BULBS, *BESIDE])
"""Eleven lights, which is what Home Assistant would switch."""
ROOMY = replace(elm_policy(), limits=EntityLimits(16, 16))
"""policy.yaml with `limits: {key_alone_max_entities: 16, witness_max_entities: 16}`."""
WITNESS_UNAVAILABLE = ("refused", "witness_unavailable")
CLIENTS_LOADED = AuditEvent.CLIENTS_LOADED


def _a_real_lounge(house: FakeHouse) -> None:
    for light in (*BULBS[3:], *BESIDE):
        house.add_entity(make_entity(light, area="lounge", platform="hue"))
    for group, members in ((LEFT, BULBS[:5]), (RIGHT, BULBS[4:])):  # they share one bulb
        entity = make_entity(group, area="lounge", platform="group")
        house.add_entity(entity, "on", entity_id=[*members])
    for light in LIGHTS:
        house.set_state(light, "on")
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOff", candidates=tuple(ROOM))
    house.script_sentence(SENTENCE, heard)


def _lounge_node_capped_at(own: int) -> ClientsDocument:
    def capped(entry: ClientEntry) -> ClientEntry:
        if entry.client.client_id != "lounge-node":
            return entry
        key_alone = replace(entry.client.key_alone, max_entities=own)
        return ClientEntry(replace(entry.client, key_alone=key_alone), entry.keys)

    document = elm_clients()
    return replace(document, entries=tuple(capped(entry) for entry in document.entries))


def _switched(cottage: Cottage) -> list[tuple[str, EntityId]]:
    calls = cottage.house.service_calls
    return sorted(
        (call.service.dotted, entity_id) for call in calls for entity_id in call.entity_ids
    )


HOW_IT_IS_ASKED: dict[str, tuple[str, dict[str, Any]]] = {
    "said to the speaker": ("handle_utterance", {"text": SENTENCE, "idempotency_key": "turn-1"}),
    "described by a model": ("act", act("turn_off", area="lounge", domain="light")),
    "written out by a model": ("act", act("turn_off", ids=ROOM)),
}


@pytest.mark.parametrize("asked", list(HOW_IT_IS_ASKED))
async def test_with_the_default_caps_the_room_needs_a_button_the_speaker_does_not_have(
    asked: str,
) -> None:
    tool, arguments = HOW_IT_IS_ASKED[asked]
    async with open_cottage(_a_real_lounge) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        written_out = asked == "written out by a model"  # thirteen WRITTEN ids are over twelve
        expected = ("refused", "too_many_targets") if written_out else WITNESS_UNAVAILABLE
        assert answer.outcome == expected
        assert cottage.house.service_calls == []
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}
        if not written_out:
            (decision,) = cottage.records(AuditKind.DECISION)
            assert (decision.tier, decision.entity_count) == (Tier.WITNESS, 11)
            assert len(decision.entity_ids) == 13  # as asked for; eleven were COUNTED


@pytest.mark.parametrize("asked", list(HOW_IT_IS_ASKED))
async def test_once_the_owner_raised_the_cap_the_room_goes_dark_on_the_key_each_light_called_once(
    asked: str,
) -> None:
    tool, arguments = HOW_IT_IS_ASKED[asked]
    async with open_cottage(_a_real_lounge, policy=ROOMY) as cottage:
        answer = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)

        assert answer.outcome == ("ok", None)
        assert answer.detail["changed"] == LIGHTS
        assert {cottage.state_of(light) for light in LIGHTS} == {"off"}  # it really happened
        assert _switched(cottage) == [("light.turn_off", light) for light in LIGHTS]  # ONCE each
        (decision,) = cottage.records(AuditKind.DECISION)
        assert (decision.tier, decision.entity_count) == (Tier.KEY_ALONE, 11)
        assert cottage.records(AuditKind.EXECUTION)[-1].entity_ids == tuple(LIGHTS)


async def test_the_whole_room_is_put_back_by_one_undo() -> None:
    async with open_cottage(_a_real_lounge, policy=ROOMY) as cottage:
        await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_off", area="lounge", domain="light"))

        undone = await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "undo-1"})

        assert undone.outcome == ("ok", None)
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}


@pytest.mark.parametrize(
    ("policy", "limit"), [(elm_policy(), 12), (ROOMY, 16), (replace(ROOMY, serial=9), 16)]
)
async def test_too_many_names_the_cap_in_force(policy: PolicyDocument, limit: int) -> None:
    async with open_cottage(_a_real_lounge, policy=policy) as cottage:
        house = await cottage.call(
            LOUNGE_NODE_KEY, "act", act("turn_off", area="*", domain="light")
        )

        assert house.outcome == ("refused", "too_many_targets")
        assert house.detail == {"limit": limit}  # never how many matched
        assert cottage.house.service_calls == []


async def test_a_speaker_the_owner_trusts_less_meets_its_own_lower_cap() -> None:
    # Ten is above the default of six and below this policy's sixteen: the file loads, and lowers.
    clients = _lounge_node_capped_at(10)
    async with open_cottage(_a_real_lounge, clients, policy=ROOMY) as cottage:
        room = await cottage.call(
            LOUNGE_NODE_KEY, "act", act("turn_off", area="lounge", domain="light")
        )
        ten = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_off", "ten", ids=LIGHTS[:10]))

        assert room.outcome == WITNESS_UNAVAILABLE  # eleven lights, over ITS ten
        assert ten.outcome == ("ok", None)
        assert len(cottage.house.service_calls) == 10


async def test_a_clients_file_that_raises_a_cap_over_the_policys_never_comes_into_force() -> None:
    async with open_cottage(_a_real_lounge) as cottage:
        await cottage.edit_clients(replace(_lounge_node_capped_at(16), serial=4))

        room = await cottage.call(
            LOUNGE_NODE_KEY, "act", act("turn_off", area="lounge", domain="light")
        )

        assert room.outcome == WITNESS_UNAVAILABLE
        assert {cottage.state_of(light) for light in LIGHTS} == {"on"}
        # Refused AT THE LOAD, as a whole: the file of before is still the one in force.
        assert len(cottage.telemetry.events_named(LogEvent.KEYS_LOAD_FAILED)) == 1
        loaded = [r.serial for r in cottage.records(AuditKind.CONFIG) if r.event is CLIENTS_LOADED]
        assert loaded == [3]
