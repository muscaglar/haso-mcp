from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, OutboxItemId
from haso_house.domain.node import HEARTBEAT_INTERVAL_S, HelloReply, NodeManifest
from haso_house.domain.outbox import (
    MAX_ANNOUNCEMENT_TTL_S,
    MAX_OUTBOX_DEPTH,
    AckResult,
    AnnouncementDraft,
    OutboxAck,
    OutboxItem,
    OutboxPriority,
)
from haso_house.domain.reasons import ReasonCode

NOW = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
KITCHEN = ClientId("kitchen-node")


def _item() -> OutboxItem:
    return OutboxItem(
        item_id=OutboxItemId("item-1"),
        client_id=KITCHEN,
        text="The washing machine has finished.",
        priority=OutboxPriority.NORMAL,
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=5),
        tainted=True,
        posted_by=ClientId("house-automations"),
    )


@pytest.mark.parametrize("text", ["", "   ", "x" * 301])
def test_an_announcement_is_one_to_300_characters(text: str) -> None:
    with pytest.raises(InvalidValueError):
        AnnouncementDraft(KITCHEN, text)


@pytest.mark.parametrize("ttl_s", [0, -5, 3600.5, 86400])
def test_an_announcement_lives_for_a_positive_time_of_at_most_an_hour(ttl_s: float) -> None:
    assert (MAX_ANNOUNCEMENT_TTL_S, MAX_OUTBOX_DEPTH) == (3600.0, 32)
    with pytest.raises(InvalidValueError):
        AnnouncementDraft(KITCHEN, "Dinner is ready.", ttl_s=ttl_s)


def test_an_announcement_defaults_to_normal_priority_and_five_minutes() -> None:
    assert AnnouncementDraft(KITCHEN, "Dinner is ready.", ttl_s=3600).ttl_s == 3600
    draft = AnnouncementDraft(KITCHEN, "Dinner is ready.")
    assert (draft.priority, draft.ttl_s) == (OutboxPriority.NORMAL, 300.0)


def test_an_item_expires_exactly_at_its_expiry() -> None:
    item = _item()

    assert not item.is_expired(NOW + timedelta(minutes=4, seconds=59))
    assert item.is_expired(NOW + timedelta(minutes=5))


def test_a_node_sees_an_item_without_who_posted_it_or_whom_it_is_for() -> None:
    assert _item().to_wire() == {
        "id": "item-1",
        "text": "The washing machine has finished.",
        "priority": "normal",
        "tainted": True,
        "created_at": "2026-03-02T08:00:00+00:00",
        "expires_at": "2026-03-02T08:05:00+00:00",
    }


def test_an_acknowledgement_names_the_item_and_what_happened() -> None:
    ack = OutboxAck(OutboxItemId("item-1"), AckResult.SPOKEN)

    assert ack.answer is None
    assert {result.value for result in AckResult} == {"spoken", "skipped", "failed"}


@pytest.mark.parametrize(
    ("name", "version", "low", "high"),
    [("", "0.1.0", 1, 1), ("n" * 65, "0.1.0", 1, 1), ("voice-node", "", 1, 1),
     ("voice-node", "0.1.0", 0, 1), ("voice-node", "0.1.0", 2, 1),
     ("voice node", "0.1.0", 1, 1), ("voice-node", "0.1.0\nlevel=error", 1, 1),
     ('voice"node', "0.1.0", 1, 1)],
)  # fmt: skip
def test_a_manifest_is_validated(name: str, version: str, low: int, high: int) -> None:
    with pytest.raises(InvalidValueError):
        NodeManifest(name, version, low, high)


def test_a_node_is_compatible_when_its_contract_range_overlaps_ours() -> None:
    assert NodeManifest("voice-node", "0.1.0", 1, 1).is_compatible
    assert NodeManifest("voice-node", "0.9.0", 1, 3).is_compatible
    assert not NodeManifest("voice-node", "2.0.0", 2, 3).is_compatible
    assert HEARTBEAT_INTERVAL_S == 30.0


def test_a_refused_hello_says_so_with_no_detail() -> None:
    refusal = ToolEnvelope.because(ReasonCode.CONTRACT_UNSUPPORTED)

    assert refusal.to_wire() == {
        "contract": 1,
        "status": "refused",
        "say": "This speaker needs an update to use the house.",
        "reason": "contract_unsupported",
    }


def test_the_hello_reply_has_the_four_documented_fields() -> None:
    reply = HelloReply(1, 1, "house://outbox/abc", 7)

    assert reply.to_wire() == {
        "contract_min": 1,
        "contract_max": 1,
        "outbox_uri": "house://outbox/abc",
        "policy_serial": 7,
    }
