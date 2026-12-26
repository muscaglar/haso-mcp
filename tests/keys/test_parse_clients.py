"""The clients.yaml parser: what it accepts and refuses, and that a refusal shows no credential."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import yaml

from haso_house.domain import (
    AnnounceSource,
    AreaId,
    Client,
    ClientConfirm,
    ClientId,
    ClientKind,
    ClientLimits,
    ClientsDocument,
    EntityRef,
    KeyAloneScope,
    LabelId,
    OutboxPriority,
    RoutineId,
    Scope,
    WitnessScope,
    key_hash,
)
from haso_house.keys import generate_key, parse_clients
from haso_house.testing import (
    HOUSE_NOTICE,
    client_entry,
    clients_document,
    operator_client,
    voice_client,
)
from tests.keys.rig import (
    ALL_HASHES,
    BUTTON,
    FIRST_HASH,
    FIRST_KEY,
    SECOND_HASH,
    SECOND_KEY,
    THIRD_HASH,
    clients,
    refusal_of,
    voice,
)

# ------------------------------------------------------------------------------------------------
# The clients.yaml parser: what it accepts, what it refuses, and what a refusal may say.
# ------------------------------------------------------------------------------------------------

LIGHT = {"domain": "light", "platform": "hue", "unique_id": "elm-hallway-ceiling"}
NOTICE = {"domain": "input_text", "platform": "input_text", "unique_id": "elm-house-notice"}
COVERS = frozenset({"cover"})


GOODNIGHT_AND_WELCOME = frozenset({RoutineId("goodnight"), RoutineId("welcome_home")})
LAPTOP = {"id": "laptop", "kind": "operator"}
NODE_SCOPES = frozenset({Scope.HOUSE_ACT, Scope.HOUSE_READ, Scope.NODE_SELF})


def node(client_id: str = "kitchen-node", **given: Any) -> Client:
    """What `voice(client_id)` of the rig describes: a kitchen node that reaches nothing yet."""
    return Client(ClientId(client_id), ClientKind.VOICE, NODE_SCOPES, AreaId("kitchen"), **given)


ACCEPTED: dict[str, tuple[dict[str, Any], ClientsDocument]] = {
    "a minimal entry gets the safe defaults, and no key": (
        clients(LAPTOP | {"scopes": ["operator:read"]}, serial=9),
        clients_document(client_entry(operator_client("laptop")), serial=9),
    ),
    "an operator may be given what people said, on top of operator:read": (
        clients(LAPTOP | {"scopes": ["operator:read", "operator:transcripts"]}),
        clients_document(client_entry(operator_client("laptop", transcripts=True))),
    ),
    "absent scopes are no scopes at all": (
        clients({"id": "kitchen-node", "kind": "voice"}),
        clients_document(
            client_entry(Client(ClientId("kitchen-node"), ClientKind.VOICE, frozenset()))
        ),
    ),
    "clients keep the order of the file": (
        clients(voice("b-node"), voice("a-node"), voice("c-node")),
        clients_document(*(client_entry(node(name)) for name in ("b-node", "a-node", "c-node"))),
    ),
    "a document without clients lets nobody in": ({"serial": 4}, clients_document(serial=4)),
    "two keys are a rotation overlap, and a key without not_after never expires": (
        clients(voice("kitchen-node", FIRST_HASH, SECOND_HASH)),
        clients_document(client_entry(node(), FIRST_KEY, SECOND_KEY)),
    ),
    "one limit is set and the others keep their defaults": (
        clients(voice(limits={"household_write_per_minute": 2})),
        clients_document(client_entry(node(limits=ClientLimits(household_write_per_minute=2)))),
    ),
    "a client may be asked first before every routine": (
        clients(voice(confirm="routines")),
        clients_document(client_entry(node(confirm=ClientConfirm.ROUTINES))),
    ),
    "and before everything": (
        clients(voice(confirm="always")),
        clients_document(client_entry(node(confirm=ClientConfirm.ALWAYS))),
    ),
    "a list of routines is the only ones there are, trimmed and each once": (
        clients(voice(routines=["goodnight", " welcome_home ", "goodnight"])),
        clients_document(client_entry(node(routines=GOODNIGHT_AND_WELCOME))),
    ),
    "the word none is no routine at all": (
        clients(voice(routines="none")),
        clients_document(client_entry(node(routines=frozenset[RoutineId]()))),
    ),
    "none in a list is a routine of that name": (
        clients(voice(routines=["none"])),
        clients_document(client_entry(node(routines=frozenset({RoutineId("none")})))),
    ),
}


@pytest.mark.parametrize("case", ACCEPTED)
def test_a_good_file_is_read_into_exactly_the_clients_it_describes(case: str) -> None:
    raw, expected = ACCEPTED[case]

    assert parse_clients(raw) == expected


def test_a_listed_helper_is_tainted_and_normal_unless_the_file_says_otherwise() -> None:
    vouched = {
        "entity": NOTICE | {"unique_id": "elm-fixed-text"},
        "priority": "high",
        "tainted": False,
    }

    document = parse_clients(clients(voice(announce_from=[{"entity": NOTICE}, vouched])))

    assert document.entries[0].client.announce_from == (
        AnnounceSource(HOUSE_NOTICE),
        AnnounceSource(
            EntityRef("input_text", "input_text", "elm-fixed-text"), OutboxPriority.HIGH, False
        ),
    )


@pytest.mark.parametrize("written", [None, "", "never", "off", "no", False, True, "ALWAYS", []])
def test_a_confirm_is_one_of_two_words_and_none_of_them_switches_a_question_off(
    written: object,
) -> None:
    # A blank value must not come to mean "as policy decides": the owner began to write a rule.
    said = refusal_of(clients(voice("kitchen-node", FIRST_HASH, confirm=written)))

    assert "clients[0].confirm (client 'kitchen-node')" in said
    assert "the word routines or the word always" in said


@pytest.mark.parametrize(
    "written",
    [None, "", [], "all", "goodnight", "None", ["goodnight", ""], ["goodnight", 7], {"a": 1}],
)
def test_routines_are_a_list_or_the_word_none_and_nothing_that_can_be_read_two_ways(
    written: object,
) -> None:
    # An empty list is "none" to one owner and "no rule" to another, so neither is guessed.
    said = refusal_of(clients(voice("kitchen-node", FIRST_HASH, routines=written)))

    assert "clients[0].routines (client 'kitchen-node')" in said
    assert "a list of routine ids of policy.yaml, or the word none" in said


@pytest.mark.parametrize("key", [{"confirm": "always"}, {"routines": "none"}])
def test_the_narrowing_keys_belong_to_a_voice_client(key: dict[str, Any]) -> None:
    said = refusal_of(clients(LAPTOP | key))

    assert "clients[0] (client 'laptop')" in said
    assert "only a voice client takes confirm and routines" in said


# ------------------------------------------------------------------------------ key expiry


def test_an_expiry_is_read_from_text_and_from_a_yaml_timestamp_alike() -> None:
    new_year = datetime(2027, 1, 1, tzinfo=UTC)
    expected = client_entry(voice_client(), FIRST_KEY, not_after=new_year).keys

    for written in ("2027-01-01T00:00:00Z", "2027-01-01T01:00:00+01:00", new_year):
        raw = clients(voice(keys=[{"sha256": FIRST_HASH, "not_after": written}]))
        stored = parse_clients(raw).entries[0].keys

        assert stored == expected
        assert stored[0].not_after is not None
        assert stored[0].not_after.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "written",
    [
        "2027-01-01T00:00:00",
        datetime(2027, 1, 1),  # noqa: DTZ001
        date(2027, 1, 1),
        "next spring",
        "",
        None,
        1_798_761_600,
        "1798761600",
    ],
    ids=["no-offset", "naive", "bare-date", "words", "empty", "blank", "seconds", "seconds-text"],
)
def test_an_expiry_that_does_not_say_which_instant_it_means_is_refused_never_guessed_at(
    written: object,
) -> None:
    # A `not_after:` left blank must not come to mean "never expires" (it would quietly widen a
    # key's lifetime), a time without an offset is no instant, and a number is not seconds
    # since 1970.
    said = refusal_of(clients(voice(keys=[{"sha256": FIRST_HASH, "not_after": written}])))

    assert "clients[0].keys[0].not_after (client 'kitchen-node')" in said
    assert "must be a timestamp with a UTC offset" in said
    assert "2027" not in said
    assert "1798761600" not in said


# ------------------------------------------------------------------------------ rate limits


def test_the_limit_names_of_the_file_are_the_documented_ones() -> None:
    # Limits are read straight into the domain's dataclass, so renaming a field there would
    # rename a key of clients.yaml, which is a public contract (docs/CONTRACTS.md section 7).
    documented = {
        "act_per_minute": 1,
        "read_per_minute": 2,
        "self_per_minute": 3,
        "operator_per_minute": 4,
        "announce_per_minute": 5,
        "challenge_mints_per_10_min": 6,
        "household_write_per_minute": 7,
    }

    document = parse_clients(clients(voice(limits=documented)))

    assert document.entries[0].client.limits == ClientLimits(1, 2, 3, 4, 5, 6, 7)
    assert set(documented) == {spec.name for spec in dataclasses.fields(ClientLimits)}


@pytest.mark.parametrize("limit", [-1, "many", None, True, 7.0, "9"])
def test_a_limit_that_is_not_a_count_is_refused(limit: object) -> None:
    said = refusal_of(clients(voice(limits={"act_per_minute": limit})))

    assert "clients[0]" in said
    assert "(client 'kitchen-node')" in said


# ------------------------------------------------------------------------------ all areas, domains


def test_areas_take_the_word_all_and_domains_narrow_either_scope() -> None:
    raw = clients(
        voice(
            key_alone={"areas": "all", "domains": ["light", " media_player "], "shared": [LIGHT]},
            witness_scope={"areas": ["lounge"], "domains": ["cover"], "labels": ["haso_witness"]},
        ),
        voice("lounge-node", witness_scope={"areas": "all"}),
    )

    kitchen, lounge = (entry.client for entry in parse_clients(raw).entries)

    assert kitchen.key_alone == KeyAloneScope(
        shared=frozenset({EntityRef(**LIGHT)}),
        all_areas=True,
        domains=frozenset({"light", "media_player"}),
    )
    assert kitchen.witness_scope == WitnessScope(
        frozenset({AreaId("lounge")}), frozenset({LabelId("haso_witness")}), False, COVERS
    )
    assert lounge.witness_scope == WitnessScope(all_areas=True)
    assert lounge.key_alone == KeyAloneScope()


def test_an_area_that_is_called_all_is_still_written_as_a_list() -> None:
    document = parse_clients(clients(voice(key_alone={"areas": ["all"]})))

    assert document.entries[0].client.key_alone == KeyAloneScope(frozenset({AreaId("all")}))


def test_areas_written_as_a_yaml_set_load_as_they_did_before_the_word_all() -> None:
    # A file that loaded yesterday must load today: a reload that fails keeps the OLD document
    # in force, and with it a key the same edit meant to revoke.
    written = yaml.safe_load("areas: !!set {kitchen, lounge}")

    document = parse_clients(clients(voice(key_alone=written, witness_scope=written)))

    rooms = frozenset({AreaId("kitchen"), AreaId("lounge")})
    assert document.entries[0].client.key_alone == KeyAloneScope(rooms)
    assert document.entries[0].client.witness_scope == WitnessScope(rooms)


@pytest.mark.parametrize("own", [1, 4, 32])
def test_a_client_can_state_its_own_lower_key_alone_cap(own: int) -> None:
    written = {"areas": ["kitchen"], "max_entities": own}

    document = parse_clients(clients(voice(key_alone=written), voice("lounge-node")))

    kitchen, lounge = (entry.client.key_alone for entry in document.entries)
    assert kitchen == KeyAloneScope(frozenset({AreaId("kitchen")}), max_entities=own)
    assert lounge.max_entities is None  # absent: the policy's cap, whatever it is


@pytest.mark.parametrize("own", [0, 33, 6.0, "6", True, None])
def test_a_clients_own_cap_is_a_whole_number_from_one_to_thirty_two(own: object) -> None:
    refusal = refusal_of(clients(voice(key_alone={"areas": ["kitchen"], "max_entities": own})))

    assert refusal.startswith(
        "clients[0].key_alone.max_entities (client 'kitchen-node'): "
        "must be a whole number from 1 to 32 "
    )


WHERE_REFUSED: dict[str, tuple[dict[str, Any], str]] = {
    "areas as a bare name": ({"areas": "kitchen"}, "areas (client 'kitchen-node'): must be a list"),
    "areas left blank": ({"areas": None}, "areas (client 'kitchen-node'): must be a list"),
    # What YAML reads when the dashes of a list are forgotten, or `all: true` is written for `all`.
    "areas as a mapping": ({"areas": {"all": True}}, "areas (client 'kitchen-node'): must be"),
    "an area that is no text": ({"areas": ["kitchen", 3]}, "areas (client 'kitchen-node'): must"),
    "a blank area": ({"areas": ["  "]}, "areas (client 'kitchen-node'): must be a list"),
    "the flag of the domain type": ({"all_areas": True}, "all_areas (client 'kitchen-node'): is"),
    "empty domains": (
        {"areas": "all", "domains": []},
        "domains (client 'kitchen-node'): must list",
    ),
    "domains left blank": ({"domains": None}, "domains (client 'kitchen-node'): must list"),
    "domains as a bare name": ({"domains": "light"}, "domains (client 'kitchen-node'): must list"),
    "a domain in capitals": ({"domains": ["Light"]}, "domains (client 'kitchen-node'): holds a na"),
    "an entity id for a domain": (
        {"domains": ["light.kitchen"]},
        "domains (client 'kitchen-node')",
    ),
    "a domain nothing acts on: lock": ({"domains": ["light", "lock"]}, "would grant nothing"),
    "a domain nothing acts on: switch": ({"domains": ["switch"]}, "would grant nothing"),
    # `script.turn_on` is in the service table, but only `run_routine` emits it, and no scope
    # narrows a routine: a scope that names scripts would configure nothing.
    "a domain only routines act on: script": ({"domains": ["script"]}, "would grant nothing"),
}


# Both scopes say WHERE in the same words, read by the same code: the key-alone scope meets every
# case, the witness scope one for `areas`, one for the flag and one for `domains`.
ALSO_IN_THE_WITNESS_SCOPE = (
    "areas as a bare name",
    "the flag of the domain type",
    "a domain nothing acts on: lock",
)


@pytest.mark.parametrize(
    ("scope", "case"),
    [
        *(("key_alone", case) for case in WHERE_REFUSED),
        *(("witness_scope", case) for case in ALSO_IN_THE_WITNESS_SCOPE),
    ],
)
def test_a_scope_that_would_mislead_its_owner_is_refused_without_repeating_it(
    scope: str, case: str
) -> None:
    written, expected = WHERE_REFUSED[case]

    said = refusal_of(clients(voice("kitchen-node", FIRST_HASH, **{scope: written})))

    assert f"clients[0].{scope}." in said
    assert expected in said
    for value in ("Light", "light.kitchen", "lock", "switch", "script", "'kitchen'"):
        assert value not in said


# ------------------------------------------------------------------------------ refusals

TWO_CLIENTS_ONE_HASH = clients(voice("kitchen-node", FIRST_HASH), voice("lounge-node", FIRST_HASH))
TWO_CLIENTS_ONE_PIN = clients(
    voice("kitchen-node", FIRST_HASH, witness=BUTTON),
    voice("lounge-node", SECOND_HASH, witness=BUTTON),
)

REFUSED: dict[str, tuple[object, tuple[str, ...]]] = {
    "a file that is a list": ([], ("the document: must be a mapping",)),
    "an unknown key at the top": ({"serial": 1, "clients": [], "colour": "green"}, ("colour:",)),
    "no serial": ({"clients": []}, ("serial:",)),
    "a serial in quotes": ({"serial": "3", "clients": []}, ("serial:",)),
    "a serial that is a flag": ({"serial": True, "clients": []}, ("serial:",)),
    "a serial below zero": ({"serial": -1, "clients": []}, ("serial:",)),
    "more than two keys": (
        clients(voice("kitchen-node", FIRST_HASH, SECOND_HASH, THIRD_HASH)),
        ("clients[0].keys (client 'kitchen-node')",),
    ),
    "an unknown kind": (
        clients(voice("kitchen-node", FIRST_HASH, kind="butler")),
        ("clients[0].kind (client 'kitchen-node')",),
    ),
    "an unknown scope": (
        clients(voice("kitchen-node", FIRST_HASH, scopes=["house:act", "house:fly"])),
        ("clients[0].scopes[1] (client 'kitchen-node')",),
    ),
    "an operator with a voice scope": (
        clients({"id": "laptop", "kind": "operator", "scopes": ["house:act"]}),
        ("clients[0] (client 'laptop')", "house:act"),
    ),
    "a voice node that would read what people said": (
        clients(voice("kitchen-node", FIRST_HASH, scopes=["house:act", "operator:transcripts"])),
        ("clients[0] (client 'kitchen-node')", "of kind voice cannot hold", "operator:transcripts"),
    ),
    "an automation client, which went with the announce hook": (
        clients({"id": "house-automations", "kind": "automation", "scopes": ["hooks:announce"]}),
        (
            "clients[0].kind (client 'house-automations')",
            "list the text helper under announce_from",
        ),
    ),
    "the scope of the announce hook": (
        clients(voice("kitchen-node", FIRST_HASH, scopes=["hooks:announce"])),
        ("clients[0].scopes[0] (client 'kitchen-node')",),
    ),
    "the limit of the announce hook": (
        clients(voice("kitchen-node", FIRST_HASH, limits={"hooks_per_minute": 12})),
        ("clients[0].limits.hooks_per_minute (client 'kitchen-node')", "not a known key"),
    ),
    "a helper of another domain": (
        clients(voice("kitchen-node", FIRST_HASH, announce_from=[{"entity": LIGHT}])),
        ("clients[0] (client 'kitchen-node')", "an input_text helper"),
    ),
    "five helpers": (
        clients(
            voice(
                "kitchen-node",
                announce_from=[{"entity": NOTICE | {"unique_id": f"n{n}"}} for n in range(5)],
            )
        ),
        ("clients[0] (client 'kitchen-node')", "at most 4"),
    ),
    "a helper on an operator": (
        clients({"id": "laptop", "kind": "operator", "announce_from": [{"entity": NOTICE}]}),
        ("clients[0] (client 'laptop')", "only a voice client"),
    ),
    "a helper whose taint is a word": (
        clients(voice("kitchen-node", announce_from=[{"entity": NOTICE, "tainted": "no"}])),
        ("clients[0].announce_from[0].tainted (client 'kitchen-node')",),
    ),
    "a helper of a priority the node does not know": (
        clients(voice("kitchen-node", announce_from=[{"entity": NOTICE, "priority": "critical"}])),
        ("clients[0].announce_from[0].priority (client 'kitchen-node')",),
    ),
    "a helper named by its entity id": (
        clients(voice("kitchen-node", announce_from=[{"entity": "input_text.house_notice"}])),
        ("clients[0].announce_from[0].entity (client 'kitchen-node')",),
    ),
    "the transcripts scope without operator:read": (
        clients({"id": "laptop", "kind": "operator", "scopes": ["operator:transcripts"]}),
        ("clients[0] (client 'laptop')", "adds to operator:read", "list both"),
    ),
    "a hash in upper case": (
        clients(voice("kitchen-node", FIRST_HASH.upper())),
        ("clients[0].keys[0].sha256 (client 'kitchen-node')",),
    ),
    "a hash that is too short": (
        clients(voice("kitchen-node", FIRST_HASH, SECOND_HASH[:63])),
        ("clients[0].keys[1].sha256 (client 'kitchen-node')",),
    ),
    "a key where its hash belongs": (
        clients(voice("kitchen-node", FIRST_KEY)),
        ("clients[0].keys[0].sha256 (client 'kitchen-node')",),
    ),
    "a key without a hash": (
        clients(voice("kitchen-node", keys=[{"not_after": "2027-01-01T00:00:00Z"}])),
        ("clients[0].keys[0].sha256 (client 'kitchen-node')",),
    ),
    # Read as "no button", many things at once would be asked of the speaker itself.
    "a witness with nothing after it": (
        clients(voice("kitchen-node", FIRST_HASH, witness=None)),
        ("clients[0].witness (client 'kitchen-node'): has nothing after it",),
    ),
    "a witness without domain": (
        clients(
            voice("kitchen-node", FIRST_HASH, witness={"platform": "esphome", "unique_id": "b"})
        ),
        ("clients[0].witness.domain (client 'kitchen-node')",),
    ),
    "an anchor without domain": (
        clients(voice("kitchen-node", FIRST_HASH, anchor={"platform": "demo", "unique_id": "s"})),
        ("clients[0].anchor.domain (client 'kitchen-node')",),
    ),
    "a shared entity without domain": (
        clients(
            voice(
                "kitchen-node",
                FIRST_HASH,
                key_alone={"areas": ["kitchen"], "shared": [LIGHT, {"platform": "hue"}]},
            )
        ),
        ("clients[0].key_alone.shared[1].domain (client 'kitchen-node')",),
    ),
    "a reference with a blank part": (
        clients(voice("kitchen-node", FIRST_HASH, witness=BUTTON | {"unique_id": "  "})),
        ("clients[0].witness.unique_id (client 'kitchen-node')",),
    ),
    "a witness that is not a binary_sensor": (
        clients(voice("kitchen-node", FIRST_HASH, witness=LIGHT)),
        ("clients[0] (client 'kitchen-node')", "witness pin"),
    ),
    "one hash under two clients": (
        TWO_CLIENTS_ONE_HASH,
        (
            "clients[1].keys[0].sha256 (client 'lounge-node')",
            "clients[0].keys[0].sha256 (client 'kitchen-node')",
        ),
    ),
    "one hash twice under one client": (
        clients(voice("kitchen-node", FIRST_HASH, FIRST_HASH)),
        ("clients[0].keys[1].sha256 (client 'kitchen-node')", "clients[0].keys[0].sha256"),
    ),
    "a duplicated client id": (
        clients(voice("kitchen-node", FIRST_HASH), voice("kitchen-node", SECOND_HASH)),
        ("clients[1].id (client 'kitchen-node')", "clients[0].id (client 'kitchen-node')"),
    ),
    "one witness pin under two clients": (
        TWO_CLIENTS_ONE_PIN,
        ("clients[1].witness (client 'lounge-node')", "clients[0].witness (client 'kitchen-node')"),
    ),
    "an unknown key in a client": (
        clients(voice("kitchen-node", FIRST_HASH, colour="green")),
        ("clients[0].colour (client 'kitchen-node')",),
    ),
    "an unknown key in a stored key": (
        clients(voice("kitchen-node", keys=[{"sha256": FIRST_HASH, "note": "old"}])),
        ("clients[0].keys[0].note (client 'kitchen-node')",),
    ),
    "an unknown key in a reference": (
        clients(voice("kitchen-node", FIRST_HASH, witness=BUTTON | {"entity_id": "x"})),
        ("clients[0].witness.entity_id (client 'kitchen-node')",),
    ),
    "an unknown key in the key-alone scope": (
        clients(voice("kitchen-node", FIRST_HASH, key_alone={"labels": ["anything"]})),
        ("clients[0].key_alone.labels (client 'kitchen-node')",),
    ),
    "an unknown key in the witness scope": (
        clients(voice("kitchen-node", FIRST_HASH, witness_scope={"shared": [LIGHT]})),
        ("clients[0].witness_scope.shared (client 'kitchen-node')",),
    ),
    "an unknown limit": (
        clients(voice("kitchen-node", FIRST_HASH, limits={"act_per_second": 5})),
        ("clients[0].limits.act_per_second (client 'kitchen-node')",),
    ),
    "a suspension that is not a boolean": (
        clients(voice("kitchen-node", FIRST_HASH, suspended="no")),
        ("clients[0].suspended (client 'kitchen-node')",),
    ),
    "a client that is not a mapping": (
        clients(voice("kitchen-node", FIRST_HASH), ["lounge-node"]),  # type: ignore[arg-type]
        ("clients[1]",),
    ),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_bad_file_is_refused_naming_the_path_and_the_client_and_never_a_hash(case: str) -> None:
    raw, expected = REFUSED[case]

    said = refusal_of(raw)

    for fragment in expected:
        assert fragment in said
    for secret in (*ALL_HASHES, FIRST_HASH.upper(), SECOND_HASH[:63], FIRST_KEY):
        assert secret not in said


@pytest.mark.parametrize("platform", ["mqtt", "template"])
def test_a_witness_that_software_can_drive_is_refused(platform: str) -> None:
    said = refusal_of(
        clients(voice("kitchen-node", FIRST_HASH, witness=BUTTON | {"platform": platform}))
    )

    assert "clients[0] (client 'kitchen-node')" in said
    assert "witness pin" in said


@pytest.mark.parametrize("client_id", [None, 7, "", "kitchen node", "k" * 65, "tab\tbed"])
def test_a_client_id_is_a_short_token_and_a_bad_one_is_not_repeated(client_id: object) -> None:
    # The id goes into log lines and metric labels as it is: no white space of ANY kind, not only
    # the space a person types by mistake.
    entry = voice("kitchen-node", FIRST_HASH)
    if client_id is None:
        del entry["id"]
    else:
        entry["id"] = client_id

    said = refusal_of(clients(entry))

    assert "clients[0].id:" in said
    assert "(client" not in said
    assert client_id in (None, 7, "") or str(client_id) not in said


# ------------------------------------------------------------------------------------------------
# What a refusal may say: never a value of the file, and never an id that is a key or a hash.
# ------------------------------------------------------------------------------------------------

PASTED = str(key_hash("a-key-pasted-into-the-wrong-place"))


@pytest.mark.parametrize(
    "entry",
    [
        voice(kind=PASTED),
        voice(scopes=[PASTED]),
        voice(area=[PASTED]),
        voice(suspended=PASTED),
        voice(limits={"act_per_minute": PASTED}),
        voice(limits={PASTED: 3}),
        voice(confirm=PASTED),
        voice(routines=PASTED),
        voice(routines={PASTED: PASTED}),
        voice(key_alone={"areas": PASTED}),
        voice(witness_scope={"domains": [PASTED]}),
        voice(witness={"domain": [PASTED], "platform": "esphome", "unique_id": "b"}),
        voice(keys=[{"sha256": FIRST_HASH, "not_after": PASTED}]),
        voice(keys=[PASTED]),
        voice(**{PASTED: "green"}),
        voice("lounge-node", PASTED, witness={"domain": "binary_sensor", "platform": PASTED}),
    ],
)
def test_a_refusal_never_repeats_a_value_or_an_odd_key_name_from_the_file(
    entry: dict[str, Any],
) -> None:
    said = refusal_of(clients(entry))

    assert PASTED not in said
    assert "clients[0]" in said


@pytest.mark.parametrize("client_id", [FIRST_HASH, FIRST_KEY, SECOND_HASH])
def test_a_client_id_that_is_a_key_or_a_hash_of_the_file_is_refused_and_not_shown(
    client_id: str,
) -> None:
    # Such an id would carry the key, or its hash, into every log line and audit record.
    raw = clients(voice(client_id, FIRST_HASH), voice("lounge-node", SECOND_HASH))

    said = refusal_of(raw)

    assert "clients[0].id:" in said
    assert client_id not in said


# ------------------------------------------------------------------------------ a credential as id

GENERATED_KEY, GENERATED_HASH = generate_key()  # its hash is in none of the files below

SECOND_FAULTS: dict[str, Callable[[str], dict[str, Any]]] = {
    "an unknown kind": lambda pasted: clients(voice(pasted, FIRST_HASH, kind="butler")),
    "a scope the kind may not hold": lambda pasted: clients(
        voice(pasted, FIRST_HASH, scopes=["house:act", "operator:read"])
    ),
    "a key without a hash": lambda pasted: clients(
        voice(pasted, keys=[{"not_after": "2027-01-01T00:00:00Z"}]),
        voice("lounge-node", FIRST_HASH),
    ),
    "a hash shared with another client": lambda pasted: clients(
        voice(pasted, FIRST_HASH), voice("lounge-node", FIRST_HASH)
    ),
    "a duplicated id": lambda pasted: clients(
        voice(pasted, FIRST_HASH), voice(pasted, SECOND_HASH)
    ),
    "a witness software can drive": lambda pasted: clients(
        voice(pasted, FIRST_HASH, witness=BUTTON | {"platform": "mqtt"})
    ),
    "its hash in upper case": lambda pasted: clients(voice(pasted, FIRST_HASH.upper())),
    "the same text where its hash belongs": lambda pasted: clients(voice(pasted, pasted)),
    "a negative limit": lambda pasted: clients(
        voice(pasted, SECOND_HASH, limits={"act_per_minute": -1}),
        voice("lounge-node", FIRST_HASH),
    ),
}


PASTED_AS_ID = {
    "key": FIRST_KEY,
    "hash": FIRST_HASH,
    "generated-key": GENERATED_KEY,
    "generated-hash": GENERATED_HASH,
    "key-inside": f"node-{GENERATED_KEY}",
}
# A key of the file is known only by its hash further down the file, so it meets every fault.
# What merely LOOKS like a key or a hash is known by its look, whatever the file holds: it meets
# one place of each kind where a refusal is worded, and the two that compare one id with another.
PASTED_WITH_A_FAULT = [
    *(("key", fault) for fault in SECOND_FAULTS),
    ("hash", "an unknown kind"),
    ("generated-key", "a hash shared with another client"),
    ("generated-key", "a duplicated id"),
    ("generated-hash", "a witness software can drive"),
    ("key-inside", "a negative limit"),
]


@pytest.mark.parametrize(("form", "fault"), PASTED_WITH_A_FAULT)
def test_a_key_or_a_hash_pasted_as_the_id_is_never_shown_whatever_else_is_wrong(
    form: str, fault: str
) -> None:
    # keygen prints a key and its hash, and either is easily pasted into `id`. The refusal then
    # goes to the journal, so it may name the place, but never that id.
    pasted = PASTED_AS_ID[form]

    said = refusal_of(SECOND_FAULTS[fault](pasted))

    assert "clients[" in said
    assert pasted not in said
    assert GENERATED_KEY not in said


def test_an_honest_id_is_still_named_when_a_key_sits_in_a_neighbours_id() -> None:
    raw = clients(voice(FIRST_KEY, FIRST_HASH), voice("lounge-node", SECOND_HASH, kind="butler"))

    said = refusal_of(raw)

    assert "clients[1].kind (client 'lounge-node')" in said
    assert FIRST_KEY not in said


def test_an_id_that_cannot_be_encoded_is_refused_and_not_shown() -> None:
    # A lone surrogate, which YAML can spell, would break every log line it got into.
    said = refusal_of(clients(voice("kit\ud800chen", FIRST_HASH)))

    assert "clients[0].id:" in said
    assert "(client" not in said
    assert said.encode("utf-8")
