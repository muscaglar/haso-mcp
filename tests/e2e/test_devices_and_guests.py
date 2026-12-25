"""A person's phone, a guest at the speaker and a tunnel, against the real server.

The server cannot tell a phone from a speaker or a guest from the owner: all of them are keys. So
what docs/SECURITY-MODEL.md promises about a lost phone, a stranger's voice and a guest key is a
promise about clients.yaml entries, and these are the entries it describes: a phone per person,
over the whole house and with their notes, and a guest key for lights and music. The page states
what such a key can STILL do as well, and that is played here too. No phone and no node is involved
(UNVERIFIED, README "Status").
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    Client,
    ClientEntry,
    ClientsDocument,
    EntityId,
    EntityLimits,
    KeyAloneScope,
    ManyWithoutWitness,
    Mount,
    PolicyDocument,
    RoutineId,
    SoftConfirmPolicy,
)
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    clients_document,
    elm_clients,
    elm_policy,
    make_entity,
    voice_client,
)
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
ASKED = ("needs_confirmation", "soft_confirmation_required")
OK = ("ok", None)
GOODNIGHT = {"routine": "goodnight", "idempotency_key": "night"}
ANAS_NOTIFY, BENS_NOTIFY = "mobile_app_ana_phone", "mobile_app_ben_phone"
SHOPPING, SPEECH = EntityId("todo.shopping"), EntityId("script.speak_in_room")
SPOTS = tuple(EntityId(f"light.lounge_spot_{number}") for number in range(7))
"""More lights than a key alone may switch in one request."""
HOUSEHOLD_YAML = """\
todo:
  lists:
    - {name: shopping, entity: {domain: todo, platform: shopping_list, unique_id: elm-list}}
phones:
  people:
    - {name: Ana, notify: mobile_app_ana_phone}
    - {name: Ben, notify: mobile_app_ben_phone}
speech:
  script: {domain: script, platform: script, unique_id: elm-speak}
  rooms: [{name: Snug}]
"""


def _phone(person: str, *, suspended: bool = False) -> Client:
    """A person's devices: the whole house and the household, and no confirm button."""
    named = voice_client(f"phone-{person}", area="hallway", household=True, suspended=suspended)
    return replace(named, key_alone=WHOLE_HOUSE)


def _clients(
    *phones: ClientEntry, serial: int, guest_routines: frozenset[RoutineId] | None = None
) -> ClientsDocument:
    guest = replace(
        voice_client("guest", area="lounge"), key_alone=LIGHTS_AND_MUSIC, routines=guest_routines
    )
    return clients_document(
        *elm_clients().entries, *phones, client_entry(guest, GUEST), serial=serial
    )


def _everybody(*, ana_suspended: bool = False, serial: int = 4) -> ClientsDocument:
    return _clients(
        client_entry(_phone("ana", suspended=ana_suspended), ANAS_PHONE),
        client_entry(_phone("ben"), BENS_PHONE),
        serial=serial,
    )


def _furnish(house: FakeHouse) -> None:
    """A lounge with many lights, and all that the household mount can write to."""
    for spot in SPOTS:
        house.add_entity(make_entity(spot, area="lounge", platform="hue"), "on")
    house.phones = {ANAS_NOTIFY: [], BENS_NOTIFY: []}
    house.add_entity(make_entity(SHOPPING, platform="shopping_list", unique_id="elm-list"))
    house.add_entity(make_entity(SPEECH, platform="script", unique_id="elm-speak"))
    house.todo_lists[SHOPPING] = []


@pytest.fixture
async def cottage(tmp_path: Path) -> AsyncGenerator[Cottage]:
    """Elm Cottage with a notes folder, a list, two people's phones and a guest key."""
    notes = tmp_path / "notes"
    notes.mkdir(mode=0o700)
    (notes / "boiler.md").write_text("# Boiler\nService is due in May.\n")
    household = tmp_path / "household.yaml"
    household.write_text(f"{HOUSEHOLD_YAML}notes:\n  directory: {notes}\n")
    async with open_cottage(_furnish, _everybody(), household_file=household) as running:
        yield running


async def _notes(cottage: Cottage, key: str) -> Answer:
    return await cottage.call(
        key, "notes_search", NOTES, claims=turn(f"notes-{key}"), mount=HOUSEHOLD
    )


async def test_a_valid_key_through_a_tunnel_opens_no_mount_and_only_the_log_can_tell(
    cottage: Cottage,
) -> None:
    # The owner's door leads to Home Assistant. Led to this server by mistake, it opens nothing;
    # and whoever looks for it in the audit trail finds nothing, as SECURITY-MODEL says.
    keys = {Mount.VOICE: ANAS_PHONE, Mount.HOUSEHOLD: ANAS_PHONE, Mount.OPERATOR: LAPTOP_KEY}
    assert set(keys) == set(Mount), "a new mount needs a row here"
    for mount, key in keys.items():
        path = f"/{mount.value}/mcp"
        assert (await cottage.rpc(key, "tools/list", {}, mount=path)).http_status == 200
        async with cottage.http(key) as http:
            tunnelled = await http.post(path, json={}, headers={"Cf-Ray": "8c0ffee-LHR"})
        assert tunnelled.status_code == 403, mount
        assert "proxied requests are refused" in tunnelled.text
    assert cottage.records(AuditKind.AUTH) == []

    assert (await cottage.call("elm-no-such-test-key", "find", {})).http_status == 401
    (audited,) = cottage.records(AuditKind.AUTH)
    assert audited.event is AuditEvent.UNKNOWN_KEY, "a refusal about a KEY is in the trail"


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

    # What others send to that phone is no request of its: household.yaml still lists it.
    note = {"person": "ana", "text": "The spare key is with Carol."}
    sent = await cottage.call(
        KITCHEN_NODE_KEY, "send_to_phone", note, claims=turn(), mount=HOUSEHOLD
    )
    assert sent.outcome == ("ok", None)
    assert [each["message"] for each in cottage.house.phones[ANAS_NOTIFY]] == [note["text"]]

    await cottage.edit_clients(_everybody(serial=6))
    assert (await cottage.call(ANAS_PHONE, "find", {})).outcome == ("ok", None)


async def test_a_phone_is_asked_before_the_house_changes_and_a_yes_opens_no_button_or_never(
    cottage: Cottage,
) -> None:
    lamp = act("turn_on", "lamp", ids=[Elm.lounge_lamp])
    asked = await cottage.call(ANAS_PHONE, "act", lamp, claims=TYPED)
    assert asked.outcome == ASKED
    assert cottage.state_of(Elm.lounge_lamp) == "off", "nothing moves before the yes"
    done = await cottage.call(
        ANAS_PHONE, "act", lamp, claims=TYPED, state=asked.state, confirm=True
    )
    assert done.outcome == OK
    assert cottage.state_of(Elm.lounge_lamp) == "on"
    routine = await cottage.call(ANAS_PHONE, "run_routine", GOODNIGHT, claims=TYPED)
    assert routine.outcome == ASKED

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


@pytest.mark.parametrize("many", list(ManyWithoutWitness))
async def test_more_lights_than_the_key_may_switch_need_only_the_phones_own_yes_unless_refused(
    many: ManyWithoutWitness,
) -> None:
    # The one thing of the WITNESS tier a lost phone can open: only the NUMBER was in the way.
    policy = replace(elm_policy(), limits=EntityLimits(many_without_witness=many))
    room = act("turn_off", area="lounge", domain="light")
    async with open_cottage(_furnish, _everybody(), policy=policy) as cottage:
        asked = await cottage.call(ANAS_PHONE, "act", room, claims=TYPED)
        assert cottage.house.service_calls == []

        if many is ManyWithoutWitness.REFUSE:
            assert asked.outcome == ("refused", "witness_unavailable")
            assert asked.state is None
            return
        assert asked.outcome == ASKED
        done = await cottage.call(
            ANAS_PHONE, "act", room, claims=TYPED, state=asked.state, confirm=True
        )
        assert done.outcome == OK
        assert {cottage.state_of(spot) for spot in SPOTS} == {"off"}


def _without_the_question(ask: str | None) -> PolicyDocument:
    """`soft_confirm: {when_no_wake_word: false}`, and Elm's good night with or without `ask`."""
    policy = elm_policy()
    routines = tuple(
        replace(each, ask=ask) if each.routine_id == "goodnight" else each
        for each in policy.routines
    )
    return replace(policy, routines=routines, soft_confirm=SoftConfirmPolicy(False, False))


@pytest.mark.parametrize(
    ("ask", "outcome"), [("Shall I say good night?", ASKED), (None, OK)], ids=["ask", "no ask"]
)
async def test_with_the_wake_word_question_off_a_phones_routine_is_asked_only_by_its_own_ask(
    ask: str | None, outcome: tuple[str, str | None]
) -> None:
    async with open_cottage(clients=_everybody(), policy=_without_the_question(ask)) as cottage:
        answer = await cottage.call(ANAS_PHONE, "run_routine", GOODNIGHT, claims=TYPED)

        assert answer.outcome == outcome
        assert len(cottage.house.service_calls) == (1 if ask is None else 0)


async def test_what_a_phone_writes_through_the_household_mount_is_not_asked_about_by_itself(
    cottage: Cottage,
) -> None:
    """With `confirm: always` in its entry it is: `test_household_questions.py` plays that."""
    writes = {
        "send_to_phone": {"person": "Ben", "text": "Ring me."},
        "say_in_room": {"room": "Snug", "text": "Ring me."},
        "todo_add": {"list": "shopping", "item": "Bread"},
        "notes_append": {"text": "Ring Ben."},
    }
    for tool, arguments in writes.items():
        written = await cottage.call(ANAS_PHONE, tool, arguments, claims=TYPED, mount=HOUSEHOLD)
        assert written.outcome == OK, (tool, written.message)

    assert len(cottage.house.phones[BENS_NOTIFY]) == 1
    assert cottage.house.script_runs == [(SPEECH, {"room": "Snug", "message": "Ring me."})]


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


async def test_to_a_guest_key_a_device_outside_its_domains_is_as_absent_as_a_made_up_one(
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


async def test_a_guest_key_runs_a_key_alone_routine_and_replaces_a_scene_a_resident_kept(
    cottage: Cottage,
) -> None:
    """Neither is bounded by its `domains`, and the documents say so before the key is issued.

    `routines: none` in its entry takes the first away, as they say too.
    """

    async def save(key: str) -> tuple[Answer, Answer]:
        scene, claims = {"name": "date night", "area": "kitchen"}, turn(f"scene-{key}")
        asked = await cottage.call(key, "save_scene", scene, claims=claims)
        assert asked.outcome == ASKED, asked.message
        return asked, await cottage.call(
            key, "save_scene", scene, claims=claims, state=asked.state, confirm=True
        )

    await save(KITCHEN_NODE_KEY)
    asked, done = await save(GUEST)
    assert asked.envelope["say"].startswith("Shall I replace date night")
    assert (done.outcome, done.detail["replaced"]) == (OK, True)

    ran = await cottage.call(GUEST, "run_routine", GOODNIGHT, claims=turn("guest-s1"))
    assert ran.outcome == OK
    assert [call.entity_ids for call in cottage.house.service_calls] == [(Elm.goodnight,)]

    await cottage.edit_clients(_clients(serial=5, guest_routines=frozenset()))
    again = await cottage.call(GUEST, "run_routine", GOODNIGHT, claims=turn("guest-s2"))
    assert again.message["error"]["message"] == "Unknown tool"
    assert len(cottage.house.service_calls) == 1
