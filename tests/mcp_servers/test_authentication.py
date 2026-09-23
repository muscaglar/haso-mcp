"""Which keys get past the door of each mount, and what the door gives away: nothing.

The 401 and the 403 are the SDK's, produced from what `StaticKeyVerifier` answers. They are tested
here through the real HTTP stack because this package's promise "a key of the wrong kind never
reaches a handler" rests on them. The 403 test is also the first SDK spike of this package: that
path (`RequireAuthMiddleware` with required scopes) was read in the SDK before it was ever run.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from haso_house.domain import EntryPoint, Mount
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    RETIRED_NODE_KEY,
    client_entry,
    clients_document,
    kitchen_node,
)
from tests.mcp_servers.harness import VALID, Mounts, post

A_TOOL_OF = {
    Mount.VOICE: EntryPoint.ACT,
    Mount.OPERATOR: EntryPoint.AUDIT_TAIL,
    Mount.HOUSEHOLD: EntryPoint.NOTES_SEARCH,
}


def _gives_nothing_away(text: str) -> bool:
    return not any(entry.value in text for entry in EntryPoint)


@pytest.mark.parametrize(
    ("mount", "key"),
    [
        (Mount.VOICE, None),
        (Mount.VOICE, ""),
        (Mount.VOICE, "no-such-key"),
        (Mount.VOICE, KITCHEN_NODE_KEY + " "),
        (Mount.OPERATOR, None),
        (Mount.HOUSEHOLD, "no-such-key"),
    ],
    ids=["no-key", "an-empty-key", "unknown", "a-key-and-a-space", "operator", "household"],
)
async def test_a_missing_or_unknown_key_is_answered_401(mount: Mount, key: str | None) -> None:
    # One verifier judges the key on every mount (tests/mcp_plumbing/test_auth.py), so every
    # kind of key is tried on one mount, and each other mount is shown to stand behind it too.
    mounts = Mounts()

    async with mounts.http(mount, key) as http:
        response = await post(http, "tools/list", {})

    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert _gives_nothing_away(response.text + str(response.headers))


async def test_an_expired_key_is_answered_401() -> None:
    expiring = client_entry(kitchen_node(), "elm-old-key", not_after=ELM_EPOCH + timedelta(hours=1))
    mounts = Mounts(document=clients_document(expiring))

    async with mounts.http(Mount.VOICE, "elm-old-key") as http:
        before = await post(http, "tools/list", {})
        await mounts.clock.advance(3601)
        after = await post(http, "tools/list", {})

    assert (before.status_code, after.status_code) == (200, 401)
    assert _gives_nothing_away(after.text + str(after.headers))


@pytest.mark.parametrize(
    ("mount", "key"),
    [
        (Mount.OPERATOR, KITCHEN_NODE_KEY),
        (Mount.VOICE, LAPTOP_KEY),
        (Mount.HOUSEHOLD, LAPTOP_KEY),
        (Mount.VOICE, RETIRED_NODE_KEY),
        (Mount.HOUSEHOLD, RETIRED_NODE_KEY),
    ],
    ids=[
        "voice-on-operator",
        "operator-on-voice",
        "operator-on-household",
        "suspended",
        "suspended-on-household",
    ],
)
async def test_a_key_of_the_wrong_kind_and_a_suspended_client_are_answered_403(
    mount: Mount, key: str
) -> None:
    mounts = Mounts()
    tool = A_TOOL_OF[mount]

    async with mounts.http(mount, key) as http:
        listing = await post(http, "tools/list", {})
        calling = await post(http, "tools/call", {"name": tool.value, "arguments": VALID[tool]})

    assert (listing.status_code, calling.status_code) == (403, 403)
    assert _gives_nothing_away(listing.text + calling.text + str(calling.headers))
    assert mounts.script.asked == [] and mounts.guard.admitted == []
