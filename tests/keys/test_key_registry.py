"""The key registry: what a presented key turns out to be, no credential shown, and keygen."""

from __future__ import annotations

import base64
import hmac
import secrets
from datetime import timedelta

import pytest

from haso_house.domain import ClientEntry, ClientId, ClientsDocument, KeyCheck, KeyStatus, key_hash
from haso_house.keys import KeyRegistry, generate_key, parse_clients
from haso_house.keys.registry import KEY_ENTROPY_BYTES
from haso_house.ports import ClientDirectory
from haso_house.testing import (
    AUTOMATIONS_KEY,
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    FakeClock,
    InMemoryKeySource,
    RecordingTelemetry,
    client_entry,
    clients_document,
    elm_clients,
    kitchen_node,
    voice_client,
)
from tests.keys.rig import clients, voice

# ------------------------------------------------------------------------------------------------
# The key registry: what a presented key turns out to be, and that no credential is ever shown.
# ------------------------------------------------------------------------------------------------

ELM_KEYS = (
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LOUNGE_NODE_KEY,
    LAPTOP_KEY,
    AUTOMATIONS_KEY,
    RETIRED_NODE_KEY,
)


async def loaded(
    document: ClientsDocument, clock: FakeClock | None = None
) -> tuple[KeyRegistry, RecordingTelemetry]:
    """A registry that has loaded `document`, with the telemetry it reports to."""
    telemetry = RecordingTelemetry()
    registry = KeyRegistry(InMemoryKeySource(document), clock or FakeClock(), telemetry)
    await registry.reload()
    return registry, telemetry


def test_the_registry_fits_the_client_directory_port() -> None:
    source = InMemoryKeySource(elm_clients())
    directory: ClientDirectory = KeyRegistry(source, FakeClock(), RecordingTelemetry())

    assert directory.serial == 0


def test_before_the_first_load_nobody_is_known() -> None:
    registry = KeyRegistry(InMemoryKeySource(elm_clients()), FakeClock(), RecordingTelemetry())

    assert registry.authenticate(KITCHEN_NODE_KEY) == KeyCheck(KeyStatus.UNKNOWN)
    assert registry.everyone() == ()
    assert registry.get(ClientId("kitchen-node")) is None


async def test_the_directory_serves_the_clients_of_the_document_in_force() -> None:
    registry, _ = await loaded(elm_clients())

    assert registry.serial == 3
    assert registry.everyone() == tuple(entry.client for entry in elm_clients().entries)
    assert registry.get(ClientId("kitchen-node")) == kitchen_node()
    assert registry.get(ClientId("nobody")) is None


# ------------------------------------------------------------------------------ the key check


async def test_both_keys_of_a_client_mid_rotation_are_valid_for_it() -> None:
    registry, _ = await loaded(elm_clients())

    for key in (KITCHEN_NODE_KEY, KITCHEN_NODE_NEXT_KEY):
        assert registry.authenticate(key) == KeyCheck(KeyStatus.VALID, kitchen_node())


async def test_once_the_rotation_is_finished_the_old_key_is_unknown() -> None:
    finished = clients_document(client_entry(kitchen_node(), KITCHEN_NODE_NEXT_KEY))
    registry, _ = await loaded(finished)

    assert registry.authenticate(KITCHEN_NODE_KEY).status is KeyStatus.UNKNOWN
    assert registry.authenticate(KITCHEN_NODE_NEXT_KEY).principal == kitchen_node()


async def test_an_unknown_key_is_unknown_and_names_nobody() -> None:
    registry, _ = await loaded(elm_clients())

    for key in ("", "not-a-key", KITCHEN_NODE_KEY + " ", str(key_hash(KITCHEN_NODE_KEY))):
        check = registry.authenticate(key)

        assert check == KeyCheck(KeyStatus.UNKNOWN)
        assert check.principal is None


async def test_a_key_at_or_past_its_expiry_is_expired_with_its_owner() -> None:
    clock = FakeClock()
    expiring = client_entry(kitchen_node(), "soon-gone", not_after=ELM_EPOCH + timedelta(hours=1))
    registry, _ = await loaded(clients_document(expiring), clock)

    await clock.advance(3599)
    assert registry.authenticate("soon-gone") == KeyCheck(KeyStatus.VALID, kitchen_node())

    await clock.advance(1)
    at_expiry = registry.authenticate("soon-gone")
    await clock.advance(86_400)

    assert at_expiry == KeyCheck(KeyStatus.EXPIRED, kitchen_node())
    assert at_expiry.principal is None
    assert registry.authenticate("soon-gone") == at_expiry


async def test_an_expired_old_key_does_not_touch_the_new_one() -> None:
    old = client_entry(kitchen_node(), "old-key", not_after=ELM_EPOCH - timedelta(days=1)).keys
    new = client_entry(kitchen_node(), "new-key").keys
    registry, _ = await loaded(clients_document(ClientEntry(kitchen_node(), old + new)))

    assert registry.authenticate("old-key").status is KeyStatus.EXPIRED
    assert registry.authenticate("new-key").status is KeyStatus.VALID


async def test_a_suspended_clients_key_is_valid_and_says_so_about_the_client() -> None:
    registry, _ = await loaded(elm_clients())

    check = registry.authenticate(RETIRED_NODE_KEY)

    assert check.status is KeyStatus.VALID
    assert check.client is not None
    assert check.client.suspended


async def test_a_key_minted_by_keygen_works_once_its_hash_is_in_the_document() -> None:
    key, stored = generate_key()
    entry = client_entry(voice_client("study-node", area="study"), key)
    registry, _ = await loaded(clients_document(entry))

    assert entry.keys[0].sha256 == stored
    assert registry.authenticate(key).status is KeyStatus.VALID


# ------------------------------------------------------------------------------ constant time


@pytest.mark.parametrize(
    "presented", [KITCHEN_NODE_KEY, RETIRED_NODE_KEY, "nobody's key"], ids=["first", "last", "none"]
)
async def test_every_stored_hash_is_compared_in_constant_time_wherever_the_match_is(
    presented: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Structural: one `hmac.compare_digest` per stored hash, whether the match is the first
    # one, the last one or none. An early exit, or an `==`, turns this red.
    registry, _ = await loaded(elm_clients())
    compared: list[tuple[str, str]] = []
    genuine = hmac.compare_digest

    def watching(left: str, right: str) -> bool:
        compared.append((left, right))
        return genuine(left, right)

    monkeypatch.setattr("haso_house.keys.registry.hmac.compare_digest", watching)

    registry.authenticate(presented)

    assert [left for left, _ in compared] == [key_hash(presented)] * len(ELM_KEYS)
    assert [right for _, right in compared] == [key_hash(key) for key in ELM_KEYS]


# ------------------------------------------------------------------------------ never raises


@pytest.mark.parametrize(
    "presented", ["", " ", "\x00", "\ud800", "kitchen\udcffnode", "ключ", "k" * 1_000_000]
)
async def test_authenticate_never_raises_whatever_it_is_handed(presented: str) -> None:
    registry, _ = await loaded(elm_clients())

    assert registry.authenticate(presented) == KeyCheck(KeyStatus.UNKNOWN)


# ------------------------------------------------------------------------------ nothing is shown


def everything_said(telemetry: RecordingTelemetry) -> str:
    return repr((telemetry.events, telemetry.spans, telemetry.metrics))


async def test_authenticate_reports_nothing_and_keeps_nothing() -> None:
    registry, telemetry = await loaded(elm_clients())
    before = everything_said(telemetry)

    for key in (KITCHEN_NODE_KEY, RETIRED_NODE_KEY, "a-stranger's-key"):
        registry.authenticate(key)

    assert everything_said(telemetry) == before
    assert "a-stranger's-key" not in repr(vars(registry))
    assert KITCHEN_NODE_KEY not in repr(vars(registry))


async def test_no_repr_and_no_telemetry_holds_a_key_or_a_hash() -> None:
    registry, telemetry = await loaded(elm_clients())
    checks = [registry.authenticate(key) for key in (*ELM_KEYS, "a-stranger's-key")]

    shown = " ".join(
        [
            repr(registry),
            str(registry),
            repr(vars(registry)),
            repr(elm_clients()),
            repr(checks),
            str(checks),
            everything_said(telemetry),
        ]
    )

    assert repr(registry) == "KeyRegistry(serial=3, clients=5)"
    for key in ELM_KEYS:
        assert key not in shown
        assert key_hash(key) not in shown


# ------------------------------------------------------------------------------------------------
# Keygen: a new key with 32 bytes of entropy, and the hash that goes into clients.yaml.
# ------------------------------------------------------------------------------------------------


def test_a_new_key_carries_thirty_two_bytes_from_the_systems_generator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked_for: list[int | None] = []
    genuine = secrets.token_urlsafe

    def watching(nbytes: int | None = None) -> str:
        asked_for.append(nbytes)
        return genuine(nbytes)

    monkeypatch.setattr("haso_house.keys.registry.secrets.token_urlsafe", watching)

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
