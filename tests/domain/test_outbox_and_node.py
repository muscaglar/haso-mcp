from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from haso_house.domain import (
    AnnouncementDraft,
    ClientId,
    InvalidValueError,
    NodeManifest,
    OutboxItem,
    OutboxItemId,
    OutboxPriority,
)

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
    )


@pytest.mark.parametrize("text", ["", "   ", "x" * 301])
def test_an_announcement_is_one_to_300_characters(text: str) -> None:
    with pytest.raises(InvalidValueError):
        AnnouncementDraft(KITCHEN, text)


@pytest.mark.parametrize("ttl_s", [0, 3600.5])
def test_an_announcement_lives_for_a_positive_time_of_at_most_an_hour(ttl_s: float) -> None:
    with pytest.raises(InvalidValueError):
        AnnouncementDraft(KITCHEN, "Dinner is ready.", ttl_s=ttl_s)
    assert AnnouncementDraft(KITCHEN, "Dinner is ready.", ttl_s=3600).ttl_s == 3600


def test_a_node_sees_an_item_without_who_posted_it_or_whom_it_is_for() -> None:
    assert _item().to_wire() == {
        "id": "item-1",
        "text": "The washing machine has finished.",
        "priority": "normal",
        "tainted": True,
        "created_at": "2026-03-02T08:00:00+00:00",
        "expires_at": "2026-03-02T08:05:00+00:00",
    }


@pytest.mark.parametrize(
    ("name", "version", "low", "high"),
    [("", "0.1.0", 1, 1), ("n" * 65, "0.1.0", 1, 1), ("voice-node", "", 1, 1),
     ("voice-node", "0.1.0", 0, 1), ("voice-node", "0.1.0", 2, 1),
     ("voice-node", "0.1.0", 1, 1_000_001), ("voice-node", "0.1.0", 1, 10**4000),
     ("voice node", "0.1.0", 1, 1), ("voice-node", "0.1.0\nlevel=error", 1, 1),
     ('voice"node', "0.1.0", 1, 1)],
)  # fmt: skip
def test_a_manifest_is_validated(name: str, version: str, low: int, high: int) -> None:
    with pytest.raises(InvalidValueError):
        NodeManifest(name, version, low, high)
