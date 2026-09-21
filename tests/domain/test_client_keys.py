"""Stored keys and the clients document: what a file may say, and what a key check answers."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain.client_keys import (
    ClientEntry,
    ClientsDocument,
    KeyCheck,
    KeyCredential,
    KeyStatus,
    key_hash,
)
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import KeyHash
from haso_house.testing.builders import client_entry, clients_document, voice_client
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, elm_clients, kitchen_node

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


def test_the_stored_form_of_a_key_is_its_hex_sha256() -> None:
    known = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"

    assert key_hash("abc") == known
    assert key_hash("abc") != key_hash("abd")


def test_a_key_stops_working_at_its_expiry() -> None:
    credential = KeyCredential(key_hash("a-test-key"), not_after=NOW)

    assert credential.is_valid_at(NOW - timedelta(seconds=1))
    assert not credential.is_valid_at(NOW)
    assert KeyCredential(key_hash("a-test-key")).is_valid_at(NOW + timedelta(days=3650))


@pytest.mark.parametrize("stored", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_a_stored_hash_is_sixty_four_lower_case_hex_characters(stored: str) -> None:
    with pytest.raises(InvalidValueError) as refusal:
        KeyCredential(KeyHash(stored))

    assert stored == "" or stored not in str(refusal.value)


def test_a_client_holds_at_most_two_keys() -> None:
    with pytest.raises(InvalidValueError):
        client_entry(voice_client(), "key-one", "key-two", "key-three")


def test_elm_cottage_has_a_client_mid_rotation_and_a_suspended_one() -> None:
    document = elm_clients()
    by_id = {str(entry.client.client_id): entry for entry in document.entries}

    assert document.serial == 3
    assert len(by_id["kitchen-node"].keys) == 2
    assert by_id["retired-node"].client.suspended
    assert by_id["lounge-node"].client.witness_pin is None
    assert by_id["lounge-node"].client.anchor is None
    assert by_id["kitchen-node"].client.anchor is not None


def test_two_entries_cannot_share_a_client_id() -> None:
    with pytest.raises(InvalidValueError) as refusal:
        clients_document(
            client_entry(voice_client("kitchen-node"), "key-one"),
            client_entry(voice_client("kitchen-node", area="lounge"), "key-two"),
        )

    assert "kitchen-node" in str(refusal.value)


def test_one_key_cannot_open_two_clients() -> None:
    with pytest.raises(InvalidValueError) as refusal:
        clients_document(
            client_entry(voice_client("kitchen-node"), "the-same-key"),
            client_entry(voice_client("lounge-node", area="lounge"), "the-same-key"),
        )

    assert key_hash("the-same-key") not in str(refusal.value)


def test_one_button_cannot_confirm_for_two_clients() -> None:
    twin = replace(kitchen_node(), client_id=voice_client("study-node").client_id)

    assert twin.witness_pin == KITCHEN_BUTTON
    with pytest.raises(InvalidValueError):
        clients_document(client_entry(kitchen_node(), "key-one"), client_entry(twin, "key-two"))


def test_a_key_check_names_a_client_exactly_when_the_key_is_known() -> None:
    client = voice_client()

    assert KeyCheck(KeyStatus.VALID, client).principal is client
    assert KeyCheck(KeyStatus.EXPIRED, client).principal is None, "attributed, never served"
    assert KeyCheck(KeyStatus.UNKNOWN).principal is None
    with pytest.raises(InvalidValueError):
        KeyCheck(KeyStatus.UNKNOWN, client)
    with pytest.raises(InvalidValueError):
        KeyCheck(KeyStatus.VALID)


def test_a_key_hash_never_shows_up_in_a_repr() -> None:
    document = elm_clients()
    hashes = [key.sha256 for entry in document.entries for key in entry.keys]

    assert isinstance(document, ClientsDocument)
    assert all(isinstance(entry, ClientEntry) for entry in document.entries)
    assert hashes
    assert not [stored for stored in hashes if stored in repr(document)]
