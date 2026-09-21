"""Static keys for the SDK: who gets a token, what it carries, and which tools a client sees."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import cast

import pytest
from mcp.server.auth.provider import AccessToken, TokenVerifier

from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.entry_points import EntryPoint, Mount, tools_of
from haso_house.domain.scopes import Scope
from haso_house.testing.builders import (
    automation_client,
    client_entry,
    clients_document,
    operator_client,
    voice_client,
)
from haso_house.testing.elm_cottage import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    LAPTOP_KEY,
    RETIRED_NODE_KEY,
    elm_clients,
    kitchen_node,
)
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from haso_house.testing.static_clients import StaticClientDirectory
from haso_mcp.auth import MOUNT_SCOPE, WITHHELD_KEY, StaticKeyVerifier, visible_tools

VOICE_SCOPES = ["house:act", "house:read", "node:self"]


def _verifier(mount: Mount, clock: FakeClock | None = None) -> StaticKeyVerifier:
    return StaticKeyVerifier(StaticClientDirectory(elm_clients(), clock or FakeClock()), mount)


async def _token(mount: Mount, key: str) -> AccessToken:
    token = await _verifier(mount).verify_token(key)
    assert token is not None
    return token


def test_the_verifier_is_what_the_sdk_asks_for() -> None:
    verifier: TokenVerifier = _verifier(Mount.VOICE)

    assert verifier is not None


def test_every_mount_has_its_own_scope_and_none_is_a_scope_a_key_can_hold() -> None:
    assert set(MOUNT_SCOPE) == set(Mount)
    assert len(set(MOUNT_SCOPE.values())) == len(Mount)
    assert not set(MOUNT_SCOPE.values()) & {scope.value for scope in Scope}
    with pytest.raises(TypeError):
        cast("dict[Mount, str]", MOUNT_SCOPE)[Mount.VOICE] = "house:read"


@pytest.mark.parametrize("key", ["", "no-such-key", KITCHEN_NODE_KEY + " ", "Bearer " + LAPTOP_KEY])
async def test_an_unknown_key_gets_no_token(key: str) -> None:
    # No token is what makes the SDK answer 401.
    assert await _verifier(Mount.VOICE).verify_token(key) is None
    assert await _verifier(Mount.OPERATOR).verify_token(key) is None


async def test_an_expired_key_gets_no_token_while_its_successor_still_works() -> None:
    clock = FakeClock()
    document = clients_document(
        client_entry(kitchen_node(), "old-key", not_after=ELM_EPOCH + timedelta(hours=1)),
        client_entry(voice_client("lounge-node", area="lounge"), "new-key"),
    )
    verifier = StaticKeyVerifier(StaticClientDirectory(document, clock), Mount.VOICE)

    assert await verifier.verify_token("old-key") is not None
    await clock.advance(3601)

    assert await verifier.verify_token("old-key") is None
    assert await verifier.verify_token("new-key") is not None


@pytest.mark.parametrize("key", [KITCHEN_NODE_KEY, KITCHEN_NODE_NEXT_KEY])
async def test_a_valid_key_becomes_a_token_for_its_client(key: str) -> None:
    token = await _token(Mount.VOICE, key)

    assert token.client_id == "kitchen-node"
    assert token.scopes == [*VOICE_SCOPES, MOUNT_SCOPE[Mount.VOICE]]
    assert token.expires_at is None, "a key's lifetime is the directory's business, every request"


@pytest.mark.parametrize("key", [KITCHEN_NODE_KEY, LAPTOP_KEY, RETIRED_NODE_KEY])
async def test_the_token_never_carries_the_presented_key(key: str) -> None:
    # The SDK keeps the token in the request context, where a handler or a repr can reach it.
    token = await _verifier(Mount.VOICE).verify_token(key)

    assert token is not None
    assert token.token == WITHHELD_KEY
    assert key not in repr(token) and key not in token.model_dump_json()


async def test_a_key_of_the_wrong_kind_lacks_the_mount_scope() -> None:
    # The SDK is told to require the mount's scope, so this is what makes it answer 403.
    voice_key_on_operator = await _token(Mount.OPERATOR, KITCHEN_NODE_KEY)
    operator_key_on_voice = await _token(Mount.VOICE, LAPTOP_KEY)
    automation_key_on_voice = await _token(Mount.VOICE, AUTOMATIONS_KEY)

    assert voice_key_on_operator.scopes == VOICE_SCOPES
    assert operator_key_on_voice.scopes == ["operator:read"]
    assert automation_key_on_voice.scopes == ["hooks:announce"]
    for token in (voice_key_on_operator, operator_key_on_voice, automation_key_on_voice):
        assert not set(token.scopes) & set(MOUNT_SCOPE.values())


async def test_each_kind_of_key_is_let_onto_its_own_mount_only() -> None:
    keys = {Mount.VOICE: KITCHEN_NODE_KEY, Mount.OPERATOR: LAPTOP_KEY, Mount.HOOKS: AUTOMATIONS_KEY}

    for mount in Mount:
        for key_mount, key in keys.items():
            token = await _token(mount, key)
            assert (MOUNT_SCOPE[mount] in token.scopes) == (mount is key_mount)


async def test_a_suspended_client_lacks_the_mount_scope_and_every_other() -> None:
    token = await _token(Mount.VOICE, RETIRED_NODE_KEY)

    assert token.client_id == "retired-node"
    assert token.scopes == []


async def test_a_suspension_takes_effect_on_the_next_request() -> None:
    directory = StaticClientDirectory(elm_clients(), FakeClock())
    verifier = StaticKeyVerifier(directory, Mount.VOICE)
    before = await verifier.verify_token(KITCHEN_NODE_KEY)

    suspended = dataclasses.replace(kitchen_node(), suspended=True)
    directory.replace(clients_document(client_entry(suspended, KITCHEN_NODE_KEY)))
    after = await verifier.verify_token(KITCHEN_NODE_KEY)

    assert before is not None and MOUNT_SCOPE[Mount.VOICE] in before.scopes
    assert after is not None and after.scopes == []


def test_a_voice_client_sees_the_voice_tools_in_catalogue_order() -> None:
    assert visible_tools(kitchen_node(), Mount.VOICE) == tools_of(Mount.VOICE)
    assert [spec.name.value for spec in visible_tools(kitchen_node(), Mount.VOICE)] == [
        "handle_utterance",
        "act",
        "run_routine",
        "find",
        "query",
        "node_hello",
        "outbox_ack",
    ]


def test_an_operator_sees_the_operator_tools_in_catalogue_order() -> None:
    assert visible_tools(operator_client(), Mount.OPERATOR) == tools_of(Mount.OPERATOR)


def test_a_tool_is_visible_only_with_its_scope() -> None:
    read_only = dataclasses.replace(kitchen_node(), scopes=frozenset({Scope.HOUSE_READ}))
    housekeeping = dataclasses.replace(kitchen_node(), scopes=frozenset({Scope.NODE_SELF}))
    nothing = dataclasses.replace(kitchen_node(), scopes=frozenset[Scope]())

    assert [s.name for s in visible_tools(read_only, Mount.VOICE)] == [
        EntryPoint.FIND,
        EntryPoint.QUERY,
    ]
    assert [s.name for s in visible_tools(housekeeping, Mount.VOICE)] == [
        EntryPoint.NODE_HELLO,
        EntryPoint.OUTBOX_ACK,
    ]
    assert visible_tools(nothing, Mount.VOICE) == ()


@pytest.mark.parametrize(
    ("client", "mount"),
    [
        (kitchen_node(), Mount.OPERATOR),
        (kitchen_node(), Mount.HOOKS),
        (operator_client(), Mount.VOICE),
        (automation_client(), Mount.VOICE),
        (automation_client(), Mount.OPERATOR),
    ],
)
def test_a_mount_shows_nothing_to_a_client_it_does_not_serve(client: Client, mount: Mount) -> None:
    assert visible_tools(client, mount) == ()


def test_the_mount_check_does_not_lean_on_kinds_never_sharing_a_scope() -> None:
    # Today no two kinds may hold the same scope, so the scope filter alone would hide another
    # mount's tools. Should that ever change, the mount must still show nothing to a kind it
    # does not serve. `Client` refuses such a client, hence the back door.
    misfit = kitchen_node()
    object.__setattr__(misfit, "kind", ClientKind.OPERATOR)

    assert misfit.has_scope(Scope.HOUSE_ACT)
    assert visible_tools(misfit, Mount.VOICE) == ()


def test_a_suspended_client_sees_nothing() -> None:
    assert (
        visible_tools(voice_client("retired-node", area="study", suspended=True), Mount.VOICE) == ()
    )


def test_the_hooks_mount_has_no_tools_even_for_the_client_it_serves() -> None:
    assert visible_tools(automation_client(), Mount.HOOKS) == ()
