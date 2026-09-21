"""Keygen: a new key with 32 bytes of entropy, and the hash that goes into clients.yaml."""

from __future__ import annotations

import base64
import secrets

import pytest

from haso_house.domain.client_keys import key_hash
from haso_house.keys import KEY_ENTROPY_BYTES, generate_key, parse_clients
from haso_house.testing.builders import voice_client
from tests.keys.clients_file import clients, voice


def test_a_new_key_carries_thirty_two_bytes_from_the_systems_generator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked_for: list[int | None] = []
    genuine = secrets.token_urlsafe

    def watching(nbytes: int | None = None) -> str:
        asked_for.append(nbytes)
        return genuine(nbytes)

    monkeypatch.setattr("haso_house.keys.secrets.token_urlsafe", watching)

    key, _ = generate_key()

    assert asked_for == [32]
    assert KEY_ENTROPY_BYTES == 32
    assert len(base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))) == 32


def test_the_returned_hash_is_the_stored_form_of_the_returned_key() -> None:
    key, stored = generate_key()

    assert stored == key_hash(key)
    assert key not in stored


def test_two_calls_differ() -> None:
    keys = {generate_key()[0] for _ in range(50)}

    assert len(keys) == 50


def test_the_printed_hash_is_accepted_by_the_parser_as_it_is() -> None:
    _, stored = generate_key()

    document = parse_clients(clients(voice("kitchen-node", stored)))

    assert document.entries[0].keys[0].sha256 == stored
    assert document.entries[0].client.client_id == voice_client().client_id
