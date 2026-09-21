"""The argument parsers of the actuating voice tools: the documented shape in, all else refused."""

from __future__ import annotations

import pytest

from haso_house.domain.actions import (
    ALL_AREAS,
    ActionKind,
    ActRequest,
    RoutineRequest,
    TargetSelector,
    UtteranceRequest,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import EntityId, IdempotencyKey, RoutineId
from haso_mcp.arguments import (
    parse_act,
    parse_handle_utterance,
    parse_query,
    parse_run_routine,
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


@pytest.mark.parametrize("missing", ["action", "targets", "idempotency_key"])
def test_act_refuses_a_missing_required_field(missing: str) -> None:
    with pytest.raises(InvalidValueError, match=rf"arguments\.{missing} is required"):
        parse_act(without(E.ACT, missing))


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
    expected = RoutineRequest(RoutineId("goodnight"), IdempotencyKey("turn-8"))

    assert parse_run_routine(documented(E.RUN_ROUTINE)) == expected
    with pytest.raises(InvalidValueError, match="routine is required"):
        parse_run_routine(without(E.RUN_ROUTINE, "routine"))
    with pytest.raises(InvalidValueError, match="routine must be a string"):
        parse_run_routine(documented(E.RUN_ROUTINE, routine=["goodnight"]))


def test_handle_utterance_reads_the_documented_shape_and_defaults_the_language() -> None:
    full = parse_handle_utterance(documented(E.HANDLE_UTTERANCE, language="de-DE"))
    short = parse_handle_utterance(without(E.HANDLE_UTTERANCE, "language"))

    assert full == UtteranceRequest(
        "turn on the kitchen lights", IdempotencyKey("turn-7"), language="de-DE"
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
