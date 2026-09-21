"""The argument parsers of the voice mount: the documented shape in, all else refused.

The sweep (test_arguments_sweep.py) breaks every field of every tool; these tests pin down what
each parser builds, its limits and the words of its refusals.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ALL_AREAS,
    MAX_ACK_ANSWER_LENGTH,
    MAX_CONTRACT_NUMBER,
    AckResult,
    ActionKind,
    ActRequest,
    EntityId,
    EntryPoint,
    FindRequest,
    IdempotencyKey,
    InvalidValueError,
    NodeManifest,
    OutboxAck,
    OutboxItemId,
    QueryKind,
    ReadQuery,
    RoutineId,
    RoutineRequest,
    TargetSelector,
    UndoRequest,
    UtteranceRequest,
)
from haso_mcp.arguments import (
    parse_act,
    parse_find,
    parse_handle_utterance,
    parse_node_hello,
    parse_notes_append,
    parse_outbox_ack,
    parse_query,
    parse_run_routine,
    parse_undo,
)
from tests.mcp_plumbing.documented_calls import documented, without

E = EntryPoint
KITCHEN_LIGHTS = (EntityId("light.kitchen_ceiling"), EntityId("light.kitchen_counter"))


def test_act_reads_the_documented_shape() -> None:
    assert parse_act(documented(E.ACT)) == ActRequest(
        kind=ActionKind.SET_BRIGHTNESS,
        targets=TargetSelector(KITCHEN_LIGHTS, area="kitchen", domain="light", name="ceiling"),
        idempotency_key=IdempotencyKey("turn-7"),
        value=40,
        unit="%",
        dry_run=True,
    )


def test_act_needs_no_value_and_takes_a_word_as_one() -> None:
    plain = parse_act(
        {"action": "turn_off", "targets": {"area": ALL_AREAS}, "idempotency_key": "turn-9"}
    )
    mode = parse_act(documented(E.ACT, action="set_hvac_mode", value="heat"))

    assert (plain.kind, plain.value, plain.unit) == (ActionKind.TURN_OFF, None, None)
    assert plain.targets == TargetSelector(area="*") and plain.targets.is_whole_house
    assert mode.value == "heat"


@pytest.mark.parametrize("action", list(ActionKind))
def test_act_accepts_every_documented_action(action: ActionKind) -> None:
    assert parse_act(documented(E.ACT, action=action.value)).kind is action


@pytest.mark.parametrize(
    "targets",
    [{}, {"entity_ids": []}, {"area": ""}, {"entity_ids": [], "name": ""}],
    ids=["no-property", "no-ids", "empty-area", "nothing-named"],
)
def test_act_refuses_targets_that_name_nothing(targets: dict[str, object]) -> None:
    with pytest.raises(InvalidValueError, match="targets must name at least one target"):
        parse_act(documented(E.ACT, targets=targets))


def test_act_accepts_twelve_explicit_ids_and_refuses_thirteen() -> None:
    ids = [f"light.spot_{number}" for number in range(13)]

    assert (
        len(parse_act(documented(E.ACT, targets={"entity_ids": ids[:12]})).targets.entity_ids) == 12
    )
    with pytest.raises(InvalidValueError, match="entity_ids must hold 0 to 12 entity ids"):
        parse_act(documented(E.ACT, targets={"entity_ids": ids}))


@pytest.mark.parametrize(
    "entity_id",
    [
        "light.*",
        "all",
        "Light.Kitchen",
        "light.kitchen ceiling",
        "light.",
        ".kitchen",
        "light.a\n",
        7,
    ],
)
def test_a_malformed_entity_id_is_refused(entity_id: object) -> None:
    with pytest.raises(InvalidValueError, match=r"entity_ids\[\] must be an entity id"):
        parse_act(documented(E.ACT, targets={"entity_ids": [entity_id]}))
    with pytest.raises(InvalidValueError, match=r"entity_ids\[\] must be an entity id"):
        parse_query(documented(E.QUERY, entity_ids=[entity_id]))


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf"), 10**400, True, None, [21], {"degrees": 21}],
    ids=["nan", "inf", "minus-inf", "beyond-float", "bool", "null", "array", "object"],
)
def test_a_value_that_no_clamp_could_compare_is_refused(value: object) -> None:
    # Every comparison with NaN is false, so NaN would walk through a clamp unclamped.
    with pytest.raises(InvalidValueError, match="value must be a finite number or a string"):
        parse_act(documented(E.ACT, value=value))


@pytest.mark.parametrize(
    ("key", "rule"),
    [
        ("", "must be 1 to 128 characters long"),
        ("k" * 129, "must be 1 to 128 characters long"),
        (7, "must be a string"),
        (None, "must be a string"),
    ],
    ids=["empty", "too-long", "number", "null"],
)
def test_an_idempotency_key_is_one_to_128_characters(key: object, rule: str) -> None:
    assert parse_act(documented(E.ACT, idempotency_key="k" * 128)).idempotency_key == "k" * 128
    assert parse_act(documented(E.ACT, idempotency_key="k")).idempotency_key == "k"
    for parse, tool in (
        (parse_act, E.ACT),
        (parse_run_routine, E.RUN_ROUTINE),
        (parse_handle_utterance, E.HANDLE_UTTERANCE),
    ):
        # The PARSER's own words, path included: the limit is not left to the domain type.
        with pytest.raises(InvalidValueError, match=rf"^arguments\.idempotency_key {rule}$"):
            parse(documented(tool, idempotency_key=key))


def test_no_argument_can_name_the_callers_area_or_identity() -> None:
    # The caller's room and identity come from its key. There is no field to put them in.
    for smuggled in ("client", "client_id", "caller_area", "session_id", "tainted"):
        with pytest.raises(InvalidValueError, match="arguments accepts only"):
            parse_act(documented(E.ACT, **{smuggled: "lounge"}))


def test_run_routine_reads_the_documented_shape() -> None:
    expected = RoutineRequest(RoutineId("goodnight"), IdempotencyKey("turn-8"), dry_run=True)

    assert parse_run_routine(documented(E.RUN_ROUTINE)) == expected


def test_dry_run_is_false_unless_said_and_is_no_part_of_the_digest() -> None:
    real, dry = parse_act(without(E.ACT, "dry_run")), parse_act(documented(E.ACT))

    assert (real.dry_run, dry.dry_run) == (False, True)
    assert real.digest == dry.digest  # a dry run, then the real call under one key: no conflict


@pytest.mark.parametrize("value", [0, 1, "true", None])
def test_a_dry_run_that_is_not_a_json_boolean_is_refused(value: object) -> None:
    with pytest.raises(InvalidValueError, match=r"^arguments\.dry_run must be true or false$"):
        parse_run_routine(documented(E.RUN_ROUTINE, dry_run=value))


def test_undo_takes_a_key_and_can_name_no_target() -> None:
    assert parse_undo(documented(E.UNDO)) == UndoRequest(IdempotencyKey("turn-9"))
    with pytest.raises(InvalidValueError, match="accepts only: idempotency_key"):
        parse_undo(documented(E.UNDO, entity_ids=["light.kitchen_ceiling"]))


def test_handle_utterance_reads_the_documented_shape_and_defaults_the_language() -> None:
    full = parse_handle_utterance(documented(E.HANDLE_UTTERANCE, language="de-DE"))
    short = parse_handle_utterance(without(E.HANDLE_UTTERANCE, "language"))

    assert full == UtteranceRequest(
        "turn on the kitchen lights", IdempotencyKey("turn-7"), language="de-DE", dry_run=True
    )
    assert short.language == UtteranceRequest("x", IdempotencyKey("k")).language == "en-GB"


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("", "must be 1 to 500 characters long"),
        ("x" * 501, "must be 1 to 500 characters long"),
        ("   ", "must not be blank"),
        ("\n\t ", "must not be blank"),
        (7, "must be a string"),
        (None, "must be a string"),
        (["turn on"], "must be a string"),
    ],
    ids=["empty", "too-long", "spaces", "whitespace", "number", "null", "array"],
)
def test_handle_utterance_refuses_text_outside_one_to_500_characters(
    text: object, rule: str
) -> None:
    assert parse_handle_utterance(documented(E.HANDLE_UTTERANCE, text="x" * 500)).text == "x" * 500
    assert parse_handle_utterance(documented(E.HANDLE_UTTERANCE, text="x")).text == "x"
    with pytest.raises(InvalidValueError, match=rf"^arguments\.text {rule}$"):
        parse_handle_utterance(documented(E.HANDLE_UTTERANCE, text=text))


@pytest.mark.parametrize("not_an_object", [None, [], "act", 7])
def test_arguments_that_are_not_an_object_are_refused(not_an_object: object) -> None:
    with pytest.raises(InvalidValueError, match="arguments must be an object"):
        parse_act(not_an_object)  # type: ignore[arg-type]  # the SDK hands over whatever arrived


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


def test_a_blank_line_is_not_something_to_note_down() -> None:
    with pytest.raises(InvalidValueError, match="must not be blank"):
        parse_notes_append({"text": "   "})
