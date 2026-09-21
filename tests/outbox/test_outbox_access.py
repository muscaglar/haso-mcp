"""Whose outbox it is: the URI, and every way of reaching for somebody else's items.

Each test here guards a security rule and goes red when that rule is removed.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import OUTBOX_URI_PREFIX, AckResult, OutboxAck
from haso_house.outbox import MIN_URI_SECRET_BYTES, WeakUriSecretError
from haso_house.ports.announcements import OutboxAccessError
from haso_house.ports.telemetry_events import LogEvent
from tests.outbox.builders import HOOKS, KITCHEN, LOUNGE, URI_SECRET, build_rig, draft, waiting


def test_a_uri_is_the_prefix_and_a_token_that_says_nothing_about_the_client() -> None:
    outbox = build_rig().outbox

    uri = outbox.uri_for(KITCHEN)

    assert re.fullmatch(re.escape(OUTBOX_URI_PREFIX) + r"[0-9a-f]{64}", uri)
    assert "kitchen" not in uri
    assert uri == outbox.uri_for(KITCHEN), "stable for the life of the process"
    assert uri != outbox.uri_for(LOUNGE)


def test_the_uri_is_derived_from_the_secret_and_the_client_id() -> None:
    uri = build_rig().outbox.uri_for(KITCHEN)
    after_a_restart_with_the_same_secret = build_rig().outbox.uri_for(KITCHEN)
    under_another_secret = build_rig(uri_secret=b"another-process-another-secret!!").outbox

    assert uri == after_a_restart_with_the_same_secret
    assert uri != under_another_secret.uri_for(KITCHEN), "or anybody could compute the token"
    assert uri != build_rig().outbox.uri_for(LOUNGE)
    token = uri.removeprefix(OUTBOX_URI_PREFIX)
    assert token != hashlib.sha256(KITCHEN.encode()).hexdigest()
    assert URI_SECRET.hex() not in uri


@pytest.mark.parametrize("length", [0, 1, MIN_URI_SECRET_BYTES - 1])
def test_a_secret_too_short_to_be_unguessable_is_refused(length: int) -> None:
    with pytest.raises(WeakUriSecretError):
        build_rig(uri_secret=b"x" * length)

    assert build_rig(uri_secret=b"x" * MIN_URI_SECRET_BYTES).outbox.uri_for(KITCHEN)


async def test_another_clients_uri_opens_nothing_in_either_direction() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("The kitchen's business."), HOOKS)

    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(rig.outbox.uri_for(KITCHEN), LOUNGE)
    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(rig.outbox.uri_for(LOUNGE), KITCHEN)

    assert rig.telemetry.events_named(LogEvent.OUTBOX_DELIVERED) == []
    assert await waiting(rig) == ["The kitchen's business."]


@pytest.mark.parametrize(
    "uri",
    [
        "",
        "kitchen-node",
        OUTBOX_URI_PREFIX,
        OUTBOX_URI_PREFIX + "guess",
        OUTBOX_URI_PREFIX + "0" * 64,
        OUTBOX_URI_PREFIX + "test-kitchen-node",
        OUTBOX_URI_PREFIX + "kitchen-node",
        "house://outbox",
        "house://persona",
        OUTBOX_URI_PREFIX + "caf\u00e9",
        OUTBOX_URI_PREFIX + "\ud800",
        "\x00",
    ],
)
async def test_a_guessed_or_malformed_uri_opens_nothing(uri: str) -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."), HOOKS)

    with pytest.raises(OutboxAccessError):
        await rig.outbox.read(uri, KITCHEN)


async def test_a_near_miss_of_the_right_uri_opens_nothing() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."), HOOKS)
    right = rig.outbox.uri_for(KITCHEN)
    near_misses = [right.upper(), right + "/", " " + right, right[:-1], right + "0"]
    near_misses.append(right.removeprefix(OUTBOX_URI_PREFIX))

    for uri in near_misses:
        with pytest.raises(OutboxAccessError):
            await rig.outbox.read(uri, KITCHEN)
    assert [item.text for item in await rig.outbox.read(right, KITCHEN)] == ["Not for strangers."]


async def test_every_refusal_looks_the_same() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Not for strangers."), HOOKS)
    attempts = (rig.outbox.uri_for(LOUNGE), OUTBOX_URI_PREFIX + "guess", "", "\ud800")

    messages: set[str] = set()
    for uri in attempts:
        with pytest.raises(OutboxAccessError) as refusal:
            await rig.outbox.read(uri, KITCHEN)
        messages.add(str(refusal.value))

    assert len(messages) == 1, "a refusal must not say whether the outbox exists"


async def test_a_reader_is_only_ever_given_its_own_items() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("for the kitchen"), HOOKS)
    await rig.outbox.enqueue(draft("for the lounge", target=LOUNGE), HOOKS)

    assert await waiting(rig, KITCHEN) == ["for the kitchen"]
    assert await waiting(rig, LOUNGE) == ["for the lounge"]
    assert await waiting(rig, ClientId("study-node")) == []


async def test_acknowledging_another_clients_item_returns_none_and_changes_nothing() -> None:
    rig = build_rig()
    item = await rig.outbox.enqueue(draft("The kitchen's business."), HOOKS)
    ack = OutboxAck(item.item_id, AckResult.SPOKEN)

    assert await rig.outbox.acknowledge(LOUNGE, ack) is None
    assert await rig.outbox.acknowledge(HOOKS, ack) is None

    assert rig.telemetry.events_named(LogEvent.OUTBOX_ACKED) == []
    assert await rig.store.load() == (item,)
    assert await waiting(rig) == ["The kitchen's business."]
    assert await rig.outbox.acknowledge(KITCHEN, ack) == item


async def test_acknowledging_an_item_nobody_has_returns_none() -> None:
    rig = build_rig()
    await rig.outbox.enqueue(draft("Dinner is ready."), HOOKS)

    ack = OutboxAck(OutboxItemId("no-such-item"), AckResult.SKIPPED)

    assert await rig.outbox.acknowledge(KITCHEN, ack) is None
    assert await waiting(rig) == ["Dinner is ready."]
