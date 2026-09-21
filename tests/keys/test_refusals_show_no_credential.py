"""What a refusal may say: never a value of the file, and never an id that is a key or a hash."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from haso_house.domain.client_keys import key_hash
from haso_house.keys import generate_key
from tests.keys.clients_file import (
    BUTTON,
    FIRST_HASH,
    FIRST_KEY,
    SECOND_HASH,
    clients,
    voice,
)
from tests.keys.refusals import refusal_of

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
        voice(witness={"domain": [PASTED], "platform": "esphome", "unique_id": "b"}),
        voice(keys=[{"sha256": FIRST_HASH, "not_after": PASTED}]),
        voice(keys=[PASTED]),
        voice(keys=[{PASTED: None}]),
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


@pytest.mark.parametrize("fault", SECOND_FAULTS)
@pytest.mark.parametrize(
    "pasted",
    [FIRST_KEY, FIRST_HASH, GENERATED_KEY, GENERATED_HASH, f"node-{GENERATED_KEY}"],
    ids=["key", "hash", "generated-key", "generated-hash", "key-inside"],
)
def test_a_key_or_a_hash_pasted_as_the_id_is_never_shown_whatever_else_is_wrong(
    pasted: str, fault: str
) -> None:
    # keygen prints a key and its hash, and either is easily pasted into `id`. The refusal then
    # goes to the journal, so it may name the place, but never that id.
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
