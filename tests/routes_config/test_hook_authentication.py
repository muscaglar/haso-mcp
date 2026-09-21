"""The announce hook checks its own key: the SDK never authenticates a custom route.

401 for no usable key, 403 for a key that is real but may not use the hook, and in neither case
does the request get as far as the use case, the call guard or even the body.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import pytest
from starlette.types import Message, Receive, Scope, Send

from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.scopes import Scope as KeyScope
from haso_house.domain.turn import TurnClaims
from haso_house.testing.builders import automation_client, operator_client, voice_client
from haso_house.testing.elm_cottage import (
    AUTOMATIONS_KEY,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    RETIRED_NODE_KEY,
)
from haso_mcp.routes import bearer_key, mount_refusal
from tests.routes_config.hook_harness import (
    HOOK,
    LAPSED_AUTOMATIONS_KEY,
    PAUSED_AUTOMATIONS_KEY,
    WASHING_DONE,
    HookHarness,
    hook_clients,
)

MALFORMED = b"{this is not json"


def _nothing_happened(harness: HookHarness) -> bool:
    return (
        harness.announce.calls == []
        and harness.guard.admitted == []
        and harness.guard.concluded == []
        and harness.ids.minted == []
    )


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer",
        "Bearer    ",
        f"Basic {AUTOMATIONS_KEY}",
        AUTOMATIONS_KEY,
        "Bearer elm-nobody-has-this-key",
        f"Bearer {LAPSED_AUTOMATIONS_KEY}",
    ],
    ids=["absent", "empty", "no-key", "blank-key", "basic", "bare-key", "unknown", "expired"],
)
async def test_without_a_valid_key_the_answer_is_401_and_nothing_else_happens(
    harness: HookHarness, authorization: str | None
) -> None:
    headers = {} if authorization is None else {"Authorization": authorization}

    async with harness.http() as http:
        response = await http.post(HOOK, json=WASHING_DONE, headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.content == b""
    assert _nothing_happened(harness)
    assert harness.telemetry.events == []
    assert harness.telemetry.spans == []


async def test_a_key_outside_the_authorization_header_is_not_a_key(harness: HookHarness) -> None:
    body = {**WASHING_DONE, "key": AUTOMATIONS_KEY}

    async with harness.http() as http:
        response = await http.post(f"{HOOK}?access_token={AUTOMATIONS_KEY}", json=body)

    assert response.status_code == 401
    assert _nothing_happened(harness)


async def test_a_key_stops_working_the_moment_its_client_is_removed(harness: HookHarness) -> None:
    assert (await harness.post()).status_code == 202
    document = hook_clients()
    kept = tuple(e for e in document.entries if e.client.client_id != "house-automations")
    harness.directory.replace(ClientsDocument(document.serial + 1, kept))

    response = await harness.post()

    assert response.status_code == 401
    assert len(harness.announce.calls) == 1


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        (KITCHEN_NODE_KEY, ReasonCode.SCOPE_MISSING),
        (LAPTOP_KEY, ReasonCode.SCOPE_MISSING),
        (PAUSED_AUTOMATIONS_KEY, ReasonCode.CLIENT_SUSPENDED),
        (RETIRED_NODE_KEY, ReasonCode.CLIENT_SUSPENDED),
    ],
    ids=["voice", "operator", "suspended-automation", "suspended-voice"],
)
async def test_a_real_key_that_may_not_use_the_hook_is_403_before_its_body_is_looked_at(
    harness: HookHarness, key: str, reason: ReasonCode
) -> None:
    # The body is malformed on purpose: a 400 here would mean it was read and parsed first.
    response = await harness.post(key=key, raw=MALFORMED)

    assert response.status_code == 403
    assert ToolEnvelope.from_wire(response.json()) == ToolEnvelope.because(reason)
    assert harness.announce.calls == []
    assert harness.guard.admitted == []
    assert harness.guard.concluded == []


def _refuse_to_be_read(harness: HookHarness) -> None:
    """Put the routes behind a caller whose body may not be touched: reading it fails the test."""
    routes = harness.app

    async def unread(scope: Scope, receive: Receive, send: Send) -> None:
        async def body_was_asked_for() -> Message:
            raise AssertionError("the body was read before the key was accepted")

        await routes(scope, body_was_asked_for, send)

    harness.app = unread


@pytest.mark.parametrize(
    ("key", "status"),
    [
        (None, 401),
        ("elm-nobody-has-this-key", 401),
        (LAPSED_AUTOMATIONS_KEY, 401),
        (KITCHEN_NODE_KEY, 403),
        (LAPTOP_KEY, 403),
        (PAUSED_AUTOMATIONS_KEY, 403),
    ],
    ids=["no-key", "unknown", "expired", "voice", "operator", "suspended"],
)
async def test_not_a_byte_of_the_body_is_read_until_the_key_has_been_accepted(
    harness: HookHarness, key: str | None, status: int
) -> None:
    _refuse_to_be_read(harness)

    response = await harness.post(key=key)

    assert response.status_code == status
    assert harness.announce.calls == []


async def test_a_body_that_never_arrives_cannot_hold_a_caller_without_a_key(
    harness: HookHarness,
) -> None:
    never = asyncio.Event()

    async def stalled() -> AsyncIterator[bytes]:
        yield b'{"target": "kitchen-node", '
        await never.wait()

    # No virtual time passes: were the body waited for first, this request would never return.
    async with harness.http() as http:
        response = await asyncio.wait_for(http.post(HOOK, content=stalled()), timeout=5)

    assert response.status_code == 401
    assert harness.clock.sleepers == 0
    assert _nothing_happened(harness)


async def test_a_usable_body_does_not_get_a_voice_key_past_the_hook(harness: HookHarness) -> None:
    response = await harness.post(key=KITCHEN_NODE_KEY)

    assert response.status_code == 403
    assert response.json()["reason"] == "scope_missing"
    assert harness.announce.calls == []


async def test_the_call_context_comes_from_the_key_and_carries_untrusted_claims(
    harness: HookHarness,
) -> None:
    await harness.clock.advance(90)

    response = await harness.post({**WASHING_DONE, "target": "lounge-node"})

    assert response.status_code == 202
    ((ctx, draft),) = harness.announce.calls
    assert ctx.client.client_id == "house-automations"
    assert ctx.client.kind is ClientKind.AUTOMATION
    assert ctx.tool is EntryPoint.HOOK_ANNOUNCE
    assert ctx.claims == TurnClaims.untrusted()
    assert ctx.request_id == "request-1"
    assert ctx.received_at == harness.clock.now()
    assert draft.target == "lounge-node"


async def test_the_bearer_scheme_is_not_case_sensitive(harness: HookHarness) -> None:
    async with harness.http() as http:
        response = await http.post(
            HOOK, json=WASHING_DONE, headers={"Authorization": f"bearer {AUTOMATIONS_KEY}"}
        )

    assert response.status_code == 202


async def test_a_padded_key_is_another_key_as_it_is_for_the_gate_and_the_sdk(
    harness: HookHarness,
) -> None:
    async with harness.http() as http:
        response = await http.post(
            HOOK, json=WASHING_DONE, headers={"Authorization": f"Bearer  {AUTOMATIONS_KEY}"}
        )

    assert response.status_code == 401
    assert harness.announce.calls == []


def test_bearer_key_reads_only_a_bearer_header() -> None:
    assert bearer_key("Bearer elm-key") == "elm-key"
    assert bearer_key("BEARER elm-key") == "elm-key"
    assert bearer_key("Bearer  elm-key ") == " elm-key "
    assert bearer_key(None) is None
    assert bearer_key("Bearer") is None
    assert bearer_key("Bearer ") is None
    assert bearer_key("Basic elm-key") is None
    assert bearer_key("elm-key") is None


def test_mount_refusal_follows_the_entry_point_catalogue() -> None:
    automation = automation_client()
    unscoped = Client(ClientId("bare-automations"), ClientKind.AUTOMATION, frozenset())

    assert mount_refusal(automation) is None
    assert mount_refusal(unscoped) is ReasonCode.SCOPE_MISSING
    assert mount_refusal(voice_client()) is ReasonCode.SCOPE_MISSING
    assert mount_refusal(operator_client()) is ReasonCode.SCOPE_MISSING
    assert mount_refusal(replace(automation, suspended=True)) is ReasonCode.CLIENT_SUSPENDED
    assert mount_refusal(voice_client(suspended=True)) is ReasonCode.CLIENT_SUSPENDED


@pytest.mark.parametrize("build", [voice_client, operator_client], ids=["voice", "operator"])
def test_the_hooks_scope_alone_does_not_make_a_key_an_automations(
    build: Callable[[], Client],
) -> None:
    client = build()
    # `Client` refuses this combination today, so the invariant is stepped around: the hook's
    # own check of the KIND must hold on the day the scope table changes.
    object.__setattr__(client, "scopes", client.scopes | {KeyScope.HOOKS_ANNOUNCE})

    assert client.has_scope(KeyScope.HOOKS_ANNOUNCE)
    assert mount_refusal(client) is ReasonCode.SCOPE_MISSING
