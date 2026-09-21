"""The argument parsers of the reading and node tools of the voice mount."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import TargetSelector
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId, OutboxItemId
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import AckResult, OutboxAck
from haso_house.domain.readings import QueryKind, ReadQuery
from haso_house.domain.resolution import FindRequest
from haso_mcp.arguments import (
    MAX_ACK_ANSWER_LENGTH,
    MAX_CONTRACT_NUMBER,
    parse_find,
    parse_node_hello,
    parse_outbox_ack,
    parse_query,
)
from tests.mcp_plumbing.documented_calls import documented, without

E = EntryPoint


def test_find_reads_the_documented_shape_and_needs_no_argument_at_all() -> None:
    assert parse_find(documented(E.FIND)) == FindRequest("ceiling", "kitchen", "light", limit=3)
    assert parse_find({}) == FindRequest()


@pytest.mark.parametrize("limit", [0, 9, -1, 2.5, 9.0, float("nan"), float("inf"), "3", True, None])
def test_find_refuses_a_limit_outside_one_to_eight(limit: object) -> None:
    assert parse_find({"limit": 8}).limit == 8
    with pytest.raises(InvalidValueError, match=r"arguments\.limit must be"):
        parse_find({"limit": limit})


def test_a_number_without_a_fraction_is_an_integer_as_the_published_schema_says() -> None:
    # JSON Schema counts 8.0 as an integer, and some clients write every number as a double. A
    # call its own schema validator accepted must not come back as "I didn't understand that".
    limit = parse_find({"limit": 8.0}).limit

    assert (limit, type(limit)) == (8, int)
    assert parse_query({"kind": "min_max_avg", "period_hours": 24.0}).period_hours == 24
    manifest = {**documented(E.NODE_HELLO)["manifest"], "contract_min": 1.0, "contract_max": 1.0}
    assert parse_node_hello({"manifest": manifest}) == NodeManifest("voice-node", "0.1.0", 1, 1)


def test_query_reads_the_documented_shape() -> None:
    assert parse_query(documented(E.QUERY)) == ReadQuery(
        kind=QueryKind.HOW_LONG_ON,
        targets=TargetSelector((EntityId("light.kitchen_ceiling"),), "kitchen", "light"),
        state="on",
        period_hours=48,
    )


def test_query_with_a_kind_alone_asks_about_the_callers_own_room_for_a_day() -> None:
    assert parse_query({"kind": "summary"}) == ReadQuery(QueryKind.SUMMARY, TargetSelector())


@pytest.mark.parametrize("kind", [None, "States", "summary ", 3, ["state"]])
def test_query_refuses_a_kind_outside_the_vocabulary(kind: object) -> None:
    with pytest.raises(InvalidValueError, match="kind must be one of: state, last_changed"):
        parse_query(documented(E.QUERY, kind=kind))
    with pytest.raises(InvalidValueError, match="kind is required"):
        parse_query(without(E.QUERY, "kind"))


def test_query_refuses_more_than_eight_ids_and_a_period_beyond_a_week() -> None:
    ids = [f"sensor.room_{number}" for number in range(9)]

    assert len(parse_query(documented(E.QUERY, entity_ids=ids[:8])).targets.entity_ids) == 8
    assert parse_query(documented(E.QUERY, period_hours=168)).period_hours == 168
    with pytest.raises(InvalidValueError, match="entity_ids must hold 0 to 8"):
        parse_query(documented(E.QUERY, entity_ids=ids))
    for hours in (0, 169, 24.5, 169.0, "24"):
        with pytest.raises(InvalidValueError, match="period_hours must be"):
            parse_query(documented(E.QUERY, period_hours=hours))
    with pytest.raises(InvalidValueError, match="arguments accepts only"):
        parse_query(documented(E.QUERY, name="ceiling"))  # `query` has no name selector


def test_node_hello_reads_the_documented_manifest() -> None:
    assert parse_node_hello(documented(E.NODE_HELLO)) == NodeManifest("voice-node", "0.1.0", 1, 1)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "n" * 65),
        ("name", "voice node"),
        ("version", 1),
        ("contract_min", 0),
        ("contract_min", 2),
        ("contract_max", "1"),
        ("contract_max", True),
    ],
)
def test_node_hello_refuses_a_manifest_outside_its_limits(field: str, value: object) -> None:
    manifest = {**documented(E.NODE_HELLO)["manifest"], field: value}

    with pytest.raises(InvalidValueError):
        parse_node_hello({"manifest": manifest})


@pytest.mark.parametrize("field", ["contract_min", "contract_max"])
def test_node_hello_caps_the_contract_numbers_a_node_may_name(field: str) -> None:
    # Both are logged as sent with every hello, and JSON admits integers thousands of digits
    # long: without a cap a node would choose the size of a log field.
    manifest = documented(E.NODE_HELLO)["manifest"]
    rule = rf"^arguments\.manifest\.{field} must be 1 to {MAX_CONTRACT_NUMBER}$"

    roomy = parse_node_hello({"manifest": {**manifest, "contract_max": MAX_CONTRACT_NUMBER}})
    assert roomy.contract_max == MAX_CONTRACT_NUMBER == 1_000_000
    for number in (MAX_CONTRACT_NUMBER + 1, 10**4000, 1e300):
        with pytest.raises(InvalidValueError, match=rule) as refusal:
            parse_node_hello({"manifest": {**manifest, field: number}})
        assert len(str(refusal.value)) < 80


def test_node_hello_refuses_a_missing_or_open_manifest() -> None:
    manifest = documented(E.NODE_HELLO)["manifest"]

    with pytest.raises(InvalidValueError, match=r"arguments\.manifest is required"):
        parse_node_hello({})
    with pytest.raises(InvalidValueError, match=r"arguments\.manifest must be an object"):
        parse_node_hello({"manifest": "voice-node"})
    with pytest.raises(InvalidValueError, match=r"arguments\.manifest accepts only"):
        parse_node_hello({"manifest": {**manifest, "area": "lounge"}})
    with pytest.raises(InvalidValueError, match=r"manifest\.version is required"):
        parse_node_hello({"manifest": {k: v for k, v in manifest.items() if k != "version"}})


@pytest.mark.parametrize("result", list(AckResult))
def test_outbox_ack_reads_the_documented_shape(result: AckResult) -> None:
    ack = parse_outbox_ack(documented(E.OUTBOX_ACK, result=result.value))

    assert (ack.item_id, ack.result) == (OutboxItemId("item-1"), result)


def test_outbox_ack_checks_the_answer_and_then_drops_it() -> None:
    # It is something a person said, and v0.1 has no use for it: what is never passed on cannot
    # reach a log or the audit trail.
    assert parse_outbox_ack(documented(E.OUTBOX_ACK)) == OutboxAck(
        OutboxItemId("item-1"), AckResult.SPOKEN, answer=None
    )
    assert parse_outbox_ack(documented(E.OUTBOX_ACK, answer="y" * MAX_ACK_ANSWER_LENGTH))
    with pytest.raises(InvalidValueError, match="answer must be 0 to 300 characters long"):
        parse_outbox_ack(documented(E.OUTBOX_ACK, answer="y" * 301))
    with pytest.raises(InvalidValueError, match="answer must be a string"):
        parse_outbox_ack(documented(E.OUTBOX_ACK, answer=None))


def test_outbox_ack_refuses_a_missing_id_and_an_unknown_result() -> None:
    with pytest.raises(InvalidValueError, match="id is required"):
        parse_outbox_ack(without(E.OUTBOX_ACK, "id"))
    with pytest.raises(InvalidValueError, match="result must be one of: spoken, skipped, failed"):
        parse_outbox_ack(documented(E.OUTBOX_ACK, result="heard"))
