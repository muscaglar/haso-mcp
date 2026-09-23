"""The argument parsers of the operator mount."""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ActionKind,
    ClientId,
    EntityId,
    EntryPoint,
    ExplainedAction,
    ExplainRequest,
    HistoryRequest,
    InvalidValueError,
    ListingKind,
    ListingRequest,
    TailRequest,
    TargetSelector,
)
from haso_mcp.arguments import (
    parse_entity_get,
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


def test_entity_get_reads_one_entity_id() -> None:
    assert parse_entity_get(documented(E.ENTITY_GET)) == EntityId("cover.lounge_blind")


def test_history_and_logbook_read_the_documented_shape() -> None:
    assert parse_history(documented(E.HISTORY)) == HistoryRequest(
        (EntityId("light.kitchen_ceiling"),), period_hours=12
    )
    assert parse_history({"entity_ids": ["switch.server_rack"]}) == HistoryRequest(
        (EntityId("switch.server_rack"),), period_hours=24
    )


@pytest.mark.parametrize(
    "occupancy_id",
    ["person.alex", "device_tracker.alex_phone", "alarm_control_panel.house"],
    ids=["person", "tracker", "alarm"],
)
def test_the_history_of_people_and_device_trackers_is_not_served(occupancy_id: str) -> None:
    # A stolen or manipulated operator key must not be a week of who was at home.
    with pytest.raises(InvalidValueError, match="is not served"):
        parse_history({"entity_ids": ["light.kitchen_ceiling", occupancy_id]})


def test_history_needs_at_least_one_id_in_a_list() -> None:
    # Unlike `query`, which falls back to the caller's room: an operator names what to look at.
    with pytest.raises(InvalidValueError, match="entity_ids is required"):
        parse_history({"period_hours": 12})
    not_a_list_of_ids: list[object] = [[], "light.kitchen_ceiling", None]
    for wrong in not_a_list_of_ids:
        with pytest.raises(InvalidValueError, match="entity_ids must"):
            parse_history({"entity_ids": wrong})


def test_policy_explain_reads_an_action() -> None:
    request = parse_policy_explain(documented(E.POLICY_EXPLAIN))

    assert request == ExplainRequest(
        client_id=ClientId("kitchen-node"),
        action=ExplainedAction(
            kind=ActionKind.SET_BRIGHTNESS,
            targets=TargetSelector(
                (EntityId("light.kitchen_ceiling"), EntityId("light.kitchen_counter")),
                area="kitchen",
                domain="light",
                name="ceiling",
            ),
            value=40,
            unit="%",
        ),
    )


def test_policy_explain_reads_an_utterance_and_defaults_the_language() -> None:
    request = parse_policy_explain({"client": "lounge-node", "utterance": "open the blind"})

    assert request == ExplainRequest(ClientId("lounge-node"), utterance="open the blind")
    assert request.language == "en-GB"
    assert (
        parse_policy_explain(
            {"client": "lounge-node", "utterance": "mach das Licht an", "language": "de-DE"}
        ).language
        == "de-DE"
    )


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
