"""Static keys for the SDK: the scope of each mount, and a token that never carries the key.

Who gets a token, and which tools a client then sees, goes through the real server:
tests/mcp_servers/test_authentication.py and tests/mcp_servers/test_tool_visibility.py.
"""

from __future__ import annotations

from typing import cast

import pytest

from haso_house.domain import Mount, Scope, key_hash
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    RETIRED_NODE_KEY,
    FakeClock,
    StaticClientDirectory,
    elm_clients,
)
from haso_mcp.auth import MOUNT_SCOPE, WITHHELD_KEY, ClientToken, StaticKeyVerifier


def _verifier(mount: Mount) -> StaticKeyVerifier:
    return StaticKeyVerifier(StaticClientDirectory(elm_clients(), FakeClock()), mount)


def test_every_mount_has_its_own_scope_and_none_is_a_scope_a_key_can_hold() -> None:
    assert set(MOUNT_SCOPE) == set(Mount)
    assert len(set(MOUNT_SCOPE.values())) == len(Mount)
    assert not set(MOUNT_SCOPE.values()) & {scope.value for scope in Scope}
    with pytest.raises(TypeError):
        cast("dict[Mount, str]", MOUNT_SCOPE)[Mount.VOICE] = "house:read"


@pytest.mark.parametrize("key", [KITCHEN_NODE_KEY, LAPTOP_KEY, RETIRED_NODE_KEY])
async def test_the_token_never_carries_the_presented_key(key: str) -> None:
    # The SDK keeps the token in the request context, where a handler or a repr can reach it.
    token = await _verifier(Mount.VOICE).verify_token(key)

    assert token is not None
    assert token.token == WITHHELD_KEY
    assert key not in repr(token) and key not in token.model_dump_json()
    assert isinstance(token, ClientToken) and token.key == key_hash(key), "a call may ask again"
    assert token.key not in repr(token) and token.key not in token.model_dump_json()
