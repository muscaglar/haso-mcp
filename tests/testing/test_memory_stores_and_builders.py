from __future__ import annotations

from datetime import timedelta

import pytest

from haso_house.domain.audit import AuditEvent, AuditKind, AuditRecord
from haso_house.domain.client_keys import key_hash
from haso_house.domain.clients import ClientKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.outbox import OutboxItem, OutboxPriority
from haso_house.domain.scopes import Scope
from haso_house.ports.stores import (
    AuditSink,
    AuditWriteError,
    KeySource,
    KeySourceError,
    OutboxCue,
    OutboxStore,
    OutboxStoreError,
)
from haso_house.testing.builders import (
    automation_client,
    call_context,
    clean_claims,
    client_entry,
    clients_document,
    make_entity,
    make_state,
    operator_client,
    voice_client,
)
from haso_house.testing.elm_cottage import KITCHEN_NODE_KEY, elm_clients
from haso_house.testing.fake_clock import ELM_EPOCH
from haso_house.testing.memory_stores import (
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
)
from haso_house.testing.recording_cue import RecordingOutboxCue


def _record(kind: AuditKind, event: AuditEvent) -> AuditRecord:
    return AuditRecord(at=ELM_EPOCH, kind=kind, event=event)


def _item(item_id: str) -> OutboxItem:
    return OutboxItem(
        OutboxItemId(item_id),
        ClientId("kitchen-node"),
        "Dinner is ready.",
        OutboxPriority.NORMAL,
        ELM_EPOCH,
        ELM_EPOCH + timedelta(minutes=5),
        tainted=True,
        posted_by=ClientId("house-automations"),
    )


async def test_the_audit_sink_appends_and_tails() -> None:
    sink = InMemoryAuditSink()
    port: AuditSink = sink
    for _ in range(5):
        await port.record(_record(AuditKind.CHALLENGE, AuditEvent.MINTED))
    await sink.record(_record(AuditKind.AUTH, AuditEvent.UNKNOWN_KEY))

    assert [record.event for record in await sink.tail(2)] == ["minted", "unknown_key"]
    assert await sink.tail(0) == ()
    assert len(await sink.tail(50)) == 6
    assert [record.event for record in sink.of_kind(AuditKind.AUTH)] == ["unknown_key"]


async def test_the_audit_sink_can_be_told_to_fail() -> None:
    sink = InMemoryAuditSink()
    sink.failing = True

    with pytest.raises(AuditWriteError):
        await sink.record(_record(AuditKind.CHALLENGE, AuditEvent.MINTED))
    assert sink.records == []


async def test_the_outbox_store_keeps_items_across_a_restart_and_forgets_discarded_ones() -> None:
    store = InMemoryOutboxStore()
    port: OutboxStore = store
    await port.put(_item("item-1"))
    await port.put(_item("item-2"))

    await store.discard(OutboxItemId("item-1"))
    await store.discard(OutboxItemId("never-existed"))

    assert [item.item_id for item in await store.load()] == ["item-2"]


async def test_the_outbox_store_can_be_told_to_fail() -> None:
    store = InMemoryOutboxStore()
    store.failing = True

    with pytest.raises(OutboxStoreError):
        await store.load()
    with pytest.raises(OutboxStoreError):
        await store.put(_item("item-1"))
    with pytest.raises(OutboxStoreError):
        await store.discard(OutboxItemId("item-1"))


async def test_the_key_source_serves_reloads_and_can_be_told_to_fail() -> None:
    source = InMemoryKeySource(elm_clients())
    port: KeySource = source

    assert (await port.load()).serial == 3
    before = await port.fingerprint()
    assert await source.fingerprint() == before, "an untouched document looks untouched"
    source.replace(clients_document(serial=4))
    assert await source.fingerprint() != before, "an edit is what the reload poll looks for"
    assert (await source.load()).entries == ()
    source.failing = True
    with pytest.raises(KeySourceError):
        await source.load()
    with pytest.raises(KeySourceError):
        await source.fingerprint()
    assert source.loads == 3


async def test_the_cue_double_remembers_what_was_cued() -> None:
    cue = RecordingOutboxCue()
    port: OutboxCue = cue

    await port.cue("house://outbox/abc")

    assert cue.cues == ["house://outbox/abc"]


def test_elm_cottage_stores_hashes_never_keys() -> None:
    kitchen = elm_clients().entries[0]

    assert kitchen.keys[0].sha256 == key_hash(KITCHEN_NODE_KEY)
    assert KITCHEN_NODE_KEY not in repr(elm_clients())


def test_builders_fill_in_what_a_test_does_not_care_about() -> None:
    entity = make_entity("light.study_desk", area="study", labels=("haso_witness",))
    state = make_state("light.study_desk", "on", brightness=200)

    assert (entity.name, entity.ref.unique_id, entity.area_id) == (
        "Study Desk",
        "elm-study-desk",
        "study",
    )
    assert "haso_witness" in entity.labels
    assert make_entity("sensor.outdoor_temperature").area_id is None
    assert state.last_changed == ELM_EPOCH
    assert state.attributes == {"brightness": 200}


def test_client_builders_give_each_kind_its_scopes() -> None:
    voice = voice_client("study-node", area="study", witness_areas=("lounge",))

    assert voice.kind is ClientKind.VOICE
    assert voice.key_alone.areas == {"study"}
    assert voice.witness_scope.areas == {"lounge"}
    assert operator_client().scopes == {Scope.OPERATOR_READ}
    assert automation_client().scopes == {Scope.HOOKS_ANNOUNCE}
    assert operator_client().area is None


def test_a_client_entry_holds_one_hash_per_key_with_the_same_expiry() -> None:
    entry = client_entry(voice_client(), "current-test-key", "next-test-key", not_after=ELM_EPOCH)

    assert [credential.sha256 for credential in entry.keys] == [
        key_hash("current-test-key"),
        key_hash("next-test-key"),
    ]
    assert all(credential.not_after == ELM_EPOCH for credential in entry.keys)


def test_a_call_context_defaults_to_a_clean_wake_word_turn() -> None:
    context = call_context(voice_client(), EntryPoint.ACT)
    noisy = call_context(voice_client(), EntryPoint.ACT, claims=clean_claims(media_playing=True))

    assert context.claims.wake_word
    assert not context.claims.tainted
    assert context.received_at == ELM_EPOCH
    assert noisy.claims.media_playing
