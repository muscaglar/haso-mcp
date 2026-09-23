"""The argument parsers of the operator mount."""

from __future__ import annotations

import pytest

from haso_house.domain import (
    EntityId,
    EntryPoint,
    HistoryRequest,
    InvalidValueError,
    ListingKind,
    ListingRequest,
    TailRequest,
)
from haso_mcp.arguments import (
    parse_handle_utterance,
    parse_history,
    parse_policy_explain,
    parse_registry_list,
    parse_tail,
)
from tests.mcp_plumbing.documented_calls import DOCUMENTED, documented

E = EntryPoint


def test_registry_list_reads_the_documented_shape_and_defaults_to_fifty_rows() -> None:
    full = parse_registry_list(documented(E.REGISTRY_LIST))
    short = parse_registry_list({"kind": "clients"})

    assert full == ListingRequest(ListingKind.ENTITIES, "kitchen", "light", limit=20)
    assert short == ListingRequest(ListingKind.CLIENTS)
    assert short.limit == 50


def test_a_tail_without_a_limit_is_the_documented_default() -> None:
    assert parse_tail({}) == TailRequest() == TailRequest(limit=50)
    assert parse_tail(documented(E.SYSTEM_LOG)) == TailRequest(10)
    with pytest.raises(InvalidValueError, match="arguments accepts only: limit"):
        parse_tail({"limit": 10, "level": "error"})


def test_history_and_logbook_read_the_documented_shape() -> None:
    assert parse_history(documented(E.HISTORY)) == HistoryRequest(
        (EntityId("light.kitchen_ceiling"),), period_hours=12
    )
    assert parse_history({"entity_ids": ["switch.server_rack"]}) == HistoryRequest(
        (EntityId("switch.server_rack"),), period_hours=24
    )


def test_history_needs_at_least_one_id_in_a_list() -> None:
    # Unlike `query`, which falls back to the caller's room: an operator names what to look at.
    with pytest.raises(InvalidValueError, match="entity_ids is required"):
        parse_history({"period_hours": 12})
    not_a_list_of_ids: list[object] = [[], "light.kitchen_ceiling", None]
    for wrong in not_a_list_of_ids:
        with pytest.raises(InvalidValueError, match="entity_ids must"):
            parse_history({"entity_ids": wrong})


@pytest.mark.parametrize(
    ("utterance", "rule"),
    [
        ("", "must be 1 to 500 characters long"),
        ("x" * 501, "must be 1 to 500 characters long"),
        ("\n\t ", "must not be blank"),
        (None, "must be a string"),
    ],
    ids=["empty", "too-long", "whitespace", "null"],
)
def test_policy_explain_refuses_the_utterances_the_real_tool_refuses(
    utterance: object, rule: str
) -> None:
    # It answers "what would happen if the client said this": the planner must never be shown
    # a sentence that `handle_utterance` would have turned away, and sees every one it takes.
    for accepted in ("x", "x" * 500):
        request = parse_policy_explain({"client": "kitchen-node", "utterance": accepted})
        assert request.utterance == accepted
        heard = parse_handle_utterance({"text": accepted, "idempotency_key": "turn-7"})
        assert heard.text == accepted
    with pytest.raises(InvalidValueError, match=rf"^arguments\.utterance {rule}$"):
        parse_policy_explain({"client": "kitchen-node", "utterance": utterance})
    with pytest.raises(InvalidValueError, match=rf"^arguments\.text {rule}$"):
        parse_handle_utterance({"text": utterance, "idempotency_key": "turn-7"})


def test_policy_explain_wants_exactly_one_of_utterance_and_action() -> None:
    action = DOCUMENTED[E.POLICY_EXPLAIN]["action"]

    with pytest.raises(InvalidValueError, match="exactly one of utterance and action"):
        parse_policy_explain({"client": "kitchen-node"})
    with pytest.raises(InvalidValueError, match="exactly one of utterance and action"):
        parse_policy_explain({"client": "kitchen-node", "utterance": "lights", "action": action})


def test_policy_explain_checks_the_action_exactly_as_act_does() -> None:
    action = DOCUMENTED[E.POLICY_EXPLAIN]["action"]

    with pytest.raises(InvalidValueError, match=r"arguments\.client is required"):
        parse_policy_explain({"action": action})
    with pytest.raises(InvalidValueError, match=r"arguments\.action\.action must be one of"):
        parse_policy_explain({"client": "kitchen-node", "action": {**action, "action": "unlock"}})
    with pytest.raises(InvalidValueError, match=r"arguments\.action\.targets must name"):
        parse_policy_explain({"client": "kitchen-node", "action": {**action, "targets": {}}})
    with pytest.raises(InvalidValueError, match=r"arguments\.action accepts only"):
        parse_policy_explain(
            {"client": "kitchen-node", "action": {**action, "idempotency_key": "turn-7"}}
        )
