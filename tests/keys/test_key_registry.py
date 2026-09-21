"""The key registry: what a presented key turns out to be, and that no credential is ever shown."""

from __future__ import annotations

import asyncio
import functools
import hmac
from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.client_keys import (
    ClientEntry,
    ClientsDocument,
    KeyCheck,
    KeyStatus,
    key_hash,
)
from haso_house.domain.ids import ClientId
from haso_house.keys import KeyRegistry, generate_key
from haso_house.ports.client_state import ClientDirectory
from haso_house.testing.builders import client_entry, clients_document, voice_client
from haso_house.testing.elm_cottage import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    elm_clients,
    kitchen_node,
)
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.memory_stores import InMemoryKeySource
from haso_house.testing.recording_telemetry import RecordingTelemetry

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

    monkeypatch.setattr("haso_house.keys.hmac.compare_digest", watching)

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


@functools.cache
def elm_registry() -> KeyRegistry:
    """One loaded registry for the property test, whose body is synchronous."""
    registry = KeyRegistry(InMemoryKeySource(elm_clients()), FakeClock(), RecordingTelemetry())
    asyncio.run(registry.reload())
    return registry


LONE_SURROGATE = st.integers(0xD800, 0xDFFF).map(chr)  # text that cannot even be encoded


@settings(max_examples=200, deadline=None, database=None)
@given(st.lists(st.one_of(st.characters(), LONE_SURROGATE), max_size=60).map("".join))
def test_any_text_that_is_not_a_key_is_unknown_and_never_an_error(presented: str) -> None:
    check = elm_registry().authenticate(presented)

    assert presented in ELM_KEYS or check == KeyCheck(KeyStatus.UNKNOWN)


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
