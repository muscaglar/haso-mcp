"""A stolen key is switched off in seconds, and its rate limit has no back door.

Revocation is an edit of clients.yaml that the 5-second poll picks up, pending confirmations
included. The rate limit counts stale confirmation states and malformed calls like any other
call, fills the audit log with one record a minute at most, and never delays a valid key.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from haso_house.domain import AuditEvent, AuditKind, ReasonCode
from haso_house.testing import KITCHEN_NODE_KEY, Elm, client_entry, kitchen_node
from tests.e2e.harness import LONG_POLL_S, Cottage, act, edited_clients, turn

OPEN_BLIND = act("open", ids=[Elm.lounge_blind])
CALLS_IN_A_MINUTE = 40
"""Ten more than `act_per_minute` allows. No virtual time passes between them."""

# -------------------------------------------------------------------------------- revocation


async def test_deleting_a_client_revokes_its_key_and_its_pending_confirmation(
    cottage: Cottage,
) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    long_poll = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=first.state))
    await cottage.clock.settle()

    await cottage.edit_clients(edited_clients("kitchen-node", serial=4))  # ... and 5 s pass

    assert (await cottage.call(KITCHEN_NODE_KEY, "find", {})).http_status == 401
    await cottage.press(Elm.kitchen_button)  # the owner of the stolen node has a finger too
    ended = await cottage.finish(long_poll, after_s=LONG_POLL_S)
    # The poll that was already inside is over within its hold. Whether it is told "suspended"
    # or "still waiting" is the use case's business; what it may never be told is "done".
    assert ended.outcome in {
        ("refused", "client_suspended"),
        ("needs_confirmation", "witness_required"),
    }
    newest_state = ended.state or first.state
    next_poll = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=newest_state)
    assert next_poll.http_status == 401
    assert cottage.state_of(Elm.lounge_blind) == "closed"
    assert cottage.link.service_calls == ()
    reloads = [r for r in cottage.records(AuditKind.CONFIG) if r.event is AuditEvent.CLIENTS_LOADED]
    assert [record.serial for record in reloads] == [3, 4]


async def test_a_client_suspended_mid_confirmation_confirms_nothing(cottage: Cottage) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    long_poll = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=first.state))
    await cottage.clock.settle()

    suspended = client_entry(replace(kitchen_node(), suspended=True), KITCHEN_NODE_KEY)
    await cottage.edit_clients(edited_clients("kitchen-node", suspended))
    await cottage.press(Elm.kitchen_button)

    ended = await cottage.finish(long_poll, after_s=LONG_POLL_S)
    assert ended.outcome == ("refused", "client_suspended")
    assert (await cottage.call(KITCHEN_NODE_KEY, "find", {})).http_status == 403
    assert cottage.state_of(Elm.lounge_blind) == "closed"


# -------------------------------------------------------------------------------- rate limit


async def test_replaying_a_stale_state_ends_in_rate_limited_with_one_record_a_minute(
    cottage: Cottage,
) -> None:
    turn_on, no_wake_word = act("turn_on", ids=[Elm.kitchen_ceiling]), turn(wake_word=False)
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", turn_on, claims=no_wake_word)

    async def replay() -> tuple[str | None, str | None]:
        answer = await cottage.call(
            KITCHEN_NODE_KEY, "act", turn_on, claims=no_wake_word, state=asked.state, confirm=True
        )
        return answer.outcome

    assert await replay() == ("ok", None)  # the honest use; every later one is stale
    outcomes = [await replay() for _ in range(CALLS_IN_A_MINUTE)]

    limited = outcomes.count(("refused", "rate_limited"))
    assert outcomes[-1] == ("refused", "rate_limited")
    assert set(outcomes) == {("refused", "challenge_unknown"), ("refused", "rate_limited")}
    assert len(cottage.link.service_calls) == 1
    on_record = cottage.records(AuditKind.TOOL_CALL, ReasonCode.RATE_LIMITED)
    assert [record.count for record in on_record] == [1]  # written at once; the rest is tallied

    await cottage.clock.advance(61.0)
    await replay()  # the tally of the closed minute is put on record with its count
    on_record = cottage.records(AuditKind.TOOL_CALL, ReasonCode.RATE_LIMITED)
    assert [record.count for record in on_record] == [1, limited - 1]


async def test_malformed_calls_are_charged_like_any_other(cottage: Cottage) -> None:
    malformed: dict[str, Any] = {"action": "explode", "targets": {}, "idempotency_key": "turn-1"}

    answers = [
        await cottage.call(KITCHEN_NODE_KEY, "act", malformed) for _ in range(CALLS_IN_A_MINUTE)
    ]

    assert answers[0].outcome == ("refused", "invalid_arguments")
    assert answers[-1].outcome == ("refused", "rate_limited")
    assert answers[-1].detail["retry_after_s"] > 0
    assert len(cottage.records(AuditKind.TOOL_CALL, ReasonCode.RATE_LIMITED)) == 1


async def test_a_valid_key_is_never_delayed_by_another_credentials_401s(cottage: Cottage) -> None:
    turned_away = [
        (await cottage.call("not-a-key-of-elm-cottage", "find", {})).http_status
        for _ in range(CALLS_IN_A_MINUTE)
    ]

    welcome = await cottage.call(KITCHEN_NODE_KEY, "find", {})

    assert set(turned_away) == {401, 429}  # the back-off did start, for that credential
    assert turned_away[-1] == 429
    assert welcome.outcome == ("ok", None)
