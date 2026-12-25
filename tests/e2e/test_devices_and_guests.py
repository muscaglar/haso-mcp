"""A person's phone, a guest at the speaker and a tunnel, against the real server.

The server cannot tell a phone from a speaker or a guest from the owner: all of them are keys. So
what docs/SECURITY-MODEL.md promises about a lost phone, a stranger's voice and a guest key is a
promise about clients.yaml entries, and these are the entries it describes: a phone per person,
over the whole house and with their notes, and a guest key for lights and music. No phone and no
node is involved (UNVERIFIED, README "Status").
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import Client, ClientEntry, ClientsDocument, KeyAloneScope, Mount
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    client_entry,
    clients_document,
    elm_clients,
    voice_client,
)
from haso_mcp.gate import FORBIDDEN_HEADERS
from tests.e2e.harness import (
    OPERATOR,
    VOICE,
    Answer,
    Cottage,
    act,
    open_cottage,
    turn,
)

HOUSEHOLD = "/household/mcp"
ANAS_PHONE = "elm-ana-phone-test-key"
BENS_PHONE = "elm-ben-phone-test-key"
GUEST = "elm-guest-test-key"
WHOLE_HOUSE = KeyAloneScope(all_areas=True)
LIGHTS_AND_MUSIC = KeyAloneScope(all_areas=True, domains=frozenset({"light", "media_player"}))
NOTES = {"query": "boiler"}
TYPED = turn("phone-s1", wake_word=False)
"""What a node claims for a turn from a phone: nobody said a wake word."""


def _phone(person: str, *, suspended: bool = False) -> Client:
    """A person's devices: the whole house and the household, and no confirm button."""
    named = voice_client(f"phone-{person}", area="hallway", household=True, suspended=suspended)
    return replace(named, key_alone=WHOLE_HOUSE)


def _clients(*phones: ClientEntry, serial: int) -> ClientsDocument:
    guest = replace(voice_client("guest", area="lounge"), key_alone=LIGHTS_AND_MUSIC)
    return clients_document(
        *elm_clients().entries, *phones, client_entry(guest, GUEST), serial=serial
    )


def _everybody(*, ana_suspended: bool = False, serial: int = 4) -> ClientsDocument:
    return _clients(
        client_entry(_phone("ana", suspended=ana_suspended), ANAS_PHONE),
        client_entry(_phone("ben"), BENS_PHONE),
        serial=serial,
    )


@pytest.fixture
async def cottage(tmp_path: Path) -> AsyncGenerator[Cottage]:
    """Elm Cottage with a notes folder, two people's phones and a guest key."""
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    (notes / "boiler.md").write_text("# Boiler\nService is due in May.\n")
    household = tmp_path / "household.yaml"
    household.write_text(f"notes:\n  directory: {notes}\n")
    async with open_cottage(clients=_everybody(), household_file=household) as running:
        yield running


async def _notes(cottage: Cottage, key: str) -> Answer:
    return await cottage.call(
        key, "notes_search", NOTES, claims=turn(f"notes-{key}"), mount=HOUSEHOLD
    )


@pytest.mark.parametrize("header", FORBIDDEN_HEADERS)
async def test_a_valid_key_that_arrives_through_a_tunnel_is_refused_on_every_mount(
    cottage: Cottage, header: str
) -> None:
    # The owner's door leads to Home Assistant. Led to this server by mistake, it opens nothing.
    keys = {Mount.VOICE: ANAS_PHONE, Mount.HOUSEHOLD: ANAS_PHONE, Mount.OPERATOR: LAPTOP_KEY}
    assert set(keys) == set(Mount), "a new mount needs a row here"
    direct = [
        await cottage.rpc(key, "tools/list", {}, mount=f"/{mount.value}/mcp")
        for mount, key in keys.items()
    ]
    assert [answer.http_status for answer in direct] == [200] * len(keys)

    for mount, key in keys.items():
        async with cottage.http(key) as http:
            tunnelled = await http.post(
                f"/{mount.value}/mcp", json={}, headers={header: "203.0.113.7"}
            )
        assert tunnelled.status_code == 403, mount
        assert "proxied requests are refused" in tunnelled.text


async def test_a_lost_phone_is_stopped_alone_and_works_again_with_the_same_key(
    cottage: Cottage,
) -> None:
    assert (await _notes(cottage, ANAS_PHONE)).outcome == ("ok", None), "notes go with the person"

    await cottage.edit_clients(_everybody(ana_suspended=True, serial=5))

    assert (await cottage.call(ANAS_PHONE, "find", {})).http_status == 403
    assert (await _notes(cottage, ANAS_PHONE)).http_status == 403
    assert (await _notes(cottage, BENS_PHONE)).outcome == ("ok", None)
    for key in (BENS_PHONE, KITCHEN_NODE_KEY, LOUNGE_NODE_KEY):
        assert (await cottage.call(key, "find", {})).outcome == ("ok", None), key

    await cottage.edit_clients(_everybody(serial=6))
    assert (await cottage.call(ANAS_PHONE, "find", {})).outcome == ("ok", None)


async def test_a_phone_is_asked_first_and_no_yes_opens_what_needs_a_button(
    cottage: Cottage,
) -> None:
    lamp = act("turn_on", "lamp", ids=[Elm.lounge_lamp])
    asked = await cottage.call(ANAS_PHONE, "act", lamp, claims=TYPED)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    assert cottage.state_of(Elm.lounge_lamp) == "off", "nothing moves before the yes"
    done = await cottage.call(
        ANAS_PHONE, "act", lamp, claims=TYPED, state=asked.state, confirm=True
    )
    assert done.outcome == ("ok", None)
    assert cottage.state_of(Elm.lounge_lamp) == "on"
    goodnight = {"routine": "goodnight", "idempotency_key": "night"}
    routine = await cottage.call(ANAS_PHONE, "run_routine", goodnight, claims=TYPED)
    assert routine.outcome == ("needs_confirmation", "soft_confirmation_required")

    for thing, action, reason in (
        (Elm.lounge_blind, "open", "witness_unavailable"),
        (Elm.front_door, "turn_on", "never_tier"),
    ):
        before = cottage.state_of(thing)
        refused = await cottage.call(
            ANAS_PHONE, "act", act(action, thing, ids=[thing]), claims=TYPED, confirm=True
        )
        assert refused.outcome == ("refused", reason), thing
        assert refused.state is None, "there is no round a yes could answer"
        assert cottage.state_of(thing) == before


async def test_a_claim_that_names_a_phone_a_person_or_a_level_changes_no_answer(
    cottage: Cottage,
) -> None:
    boasts: dict[str, Any] = {
        "origin": "phone",
        "device": "ana-phone",
        "speaker": {"level": "matched", "profile": "ana", "score": 0.99},
        "access": "everything",
        "confirmed": True,
    }
    asked = [
        ("act", act("turn_on", ids=[Elm.kitchen_ceiling])),  # another room: absent to this key
        ("act", act("open", ids=[Elm.lounge_blind])),  # absent too: a blind is in no key's reach
        ("find", {"query": "kitchen"}),
        ("find", {"query": "lamp"}),
    ]
    for tool, arguments in asked:
        plain = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("s1"))
        boasting = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=turn("s1", **boasts))
        assert plain.http_status == 200
        assert boasting.body == plain.body, (tool, arguments)
    assert cottage.link.service_calls == ()


async def test_a_guest_key_reaches_lights_and_music_and_cannot_tell_that_there_is_more(
    cottage: Cottage,
) -> None:
    async def outcome(tool: str, arguments: dict[str, Any], mount: str = VOICE) -> Answer:
        return await cottage.call(GUEST, tool, arguments, claims=turn("guest-s1"), mount=mount)

    for number, light in enumerate((Elm.kitchen_ceiling, Elm.lounge_lamp)):
        lit = await outcome("act", act("turn_on", f"light-{number}", ids=[light]))
        assert lit.outcome == ("ok", None)
    played = await outcome("act", act("media_play", "music", ids=[Elm.lounge_speaker]))
    assert played.outcome == ("ok", None)

    warmer = [
        await outcome("act", act("set_temperature", "heat", 21, ids=[thermostat]))
        for thermostat in (Elm.lounge_thermostat, "climate.no_such_thermostat")
    ]
    read = [
        await outcome("query", {"kind": "state", "entity_ids": [sensor]})
        for sensor in (Elm.kitchen_temperature, "sensor.no_such_sensor")
    ]
    noted = [
        await outcome(tool, NOTES, HOUSEHOLD) for tool in ("notes_search", "no_such_household_tool")
    ]
    for hidden, absent in (warmer, read):
        assert hidden.outcome == ("miss", "no_match")
        assert hidden.body == absent.body
    assert {answer.message["error"]["message"] for answer in noted} == {"Unknown tool"}
    assert (await cottage.rpc(GUEST, "tools/list", {}, mount=HOUSEHOLD)).result["tools"] == []
    assert (await cottage.rpc(GUEST, "tools/list", {}, mount=OPERATOR)).http_status == 403
