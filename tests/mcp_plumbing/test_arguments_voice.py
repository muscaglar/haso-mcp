"""The argument parsers of the voice mount: the documented shape in, all else refused.

The sweep (test_arguments_sweep.py) breaks every field of every tool; these tests pin down what
each parser builds, its limits and the words of its refusals. What a sentence may be is pinned
for `handle_utterance` and `policy_explain` together, in test_arguments_operator.py.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ALL_AREAS,
    MAX_CONTRACT_NUMBER,
    ActionKind,
    EntryPoint,
    FindRequest,
    IdempotencyKey,
    InvalidValueError,
    LightLook,
    QueryKind,
    ReadQuery,
    TargetSelector,
    UtteranceRequest,
)
from haso_mcp.arguments import (
    parse_act,
    parse_find,
    parse_handle_utterance,
    parse_location,
    parse_node_hello,
    parse_query,
    parse_run_routine,
)
from tests.mcp_plumbing.documented_calls import documented, without

E = EntryPoint


def test_act_needs_no_value_and_takes_a_word_as_one() -> None:
    plain = parse_act(
        {"action": "turn_off", "targets": {"area": ALL_AREAS}, "idempotency_key": "turn-9"}
    )
    mode = parse_act(documented(E.ACT, action="set_hvac_mode", value="heat"))

    assert (plain.kind, plain.value, plain.unit) == (ActionKind.TURN_OFF, None, None)
    assert plain.targets == TargetSelector(area="*") and plain.targets.is_whole_house
    assert mode.value == "heat"


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf"), 10**400, True, None],
    ids=["nan", "inf", "minus-inf", "beyond-float", "bool", "null"],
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
    ],
    ids=["empty", "too-long", "number"],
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


@pytest.mark.parametrize("value", [0, "true", None])
def test_a_dry_run_that_is_not_a_json_boolean_is_refused(value: object) -> None:
    with pytest.raises(InvalidValueError, match=r"^arguments\.dry_run must be true or false$"):
        parse_run_routine(documented(E.RUN_ROUTINE, dry_run=value))


@pytest.mark.parametrize("value", [1, 360, 360.0, 10080])
def test_a_routines_length_is_a_whole_number_of_minutes(value: float) -> None:
    request = parse_run_routine(documented(E.RUN_ROUTINE, for_minutes=value))

    assert request.for_minutes == value
    assert isinstance(request.for_minutes, int)
    assert parse_run_routine(without(E.RUN_ROUTINE, "for_minutes")).for_minutes is None


@pytest.mark.parametrize("value", [0, -15, 1.5, 21600, 10081, None, True, "360", [360]])
def test_a_length_that_is_no_number_of_minutes_is_refused_and_never_read_as_no_length(
    value: object,
) -> None:
    # 21600 is six hours in SECONDS: a caller that mixed the units up is told, and nothing runs.
    with pytest.raises(InvalidValueError, match=r"^arguments\.for_minutes "):
        parse_run_routine(documented(E.RUN_ROUTINE, for_minutes=value))


def test_handle_utterance_reads_the_documented_shape_and_defaults_the_language() -> None:
    full = parse_handle_utterance(documented(E.HANDLE_UTTERANCE, language="de-DE"))
    short = parse_handle_utterance(without(E.HANDLE_UTTERANCE, "language"))

    assert full == UtteranceRequest(
        "turn on the kitchen lights", IdempotencyKey("turn-7"), language="de-DE", dry_run=True
    )
    assert short.language == UtteranceRequest("x", IdempotencyKey("k")).language == "en-GB"


@pytest.mark.parametrize("not_an_object", [None, []])
def test_arguments_that_are_not_an_object_are_refused(not_an_object: object) -> None:
    with pytest.raises(InvalidValueError, match="arguments must be an object"):
        parse_act(not_an_object)  # type: ignore[arg-type]  # the SDK hands over whatever arrived


def test_find_reads_the_documented_shape_and_needs_no_argument_at_all() -> None:
    assert parse_find(documented(E.FIND)) == FindRequest("ceiling", "kitchen", "light", limit=3)
    assert parse_find({}) == FindRequest()


def test_location_takes_no_argument_and_names_the_rule_but_never_the_key_it_was_sent() -> None:
    assert parse_location({}) is None
    for sent in ({"decimals": 5}, {"zzMARKERzz": True}):
        with pytest.raises(InvalidValueError) as refusal:
            parse_location(sent)
        assert str(refusal.value) == "arguments accepts only: no key at all"


def test_query_with_a_kind_alone_asks_about_the_callers_own_room_for_a_day() -> None:
    assert parse_query({"kind": "summary"}) == ReadQuery(QueryKind.SUMMARY, TargetSelector())


@pytest.mark.parametrize(
    ("field", "value"),
    [("name", "n" * 65), ("name", "voice node"), ("contract_min", 2), ("contract_max", True)],
    ids=["a-name-too-long", "a-name-of-two-words", "min-above-max", "a-flag-for-a-number"],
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


# ------------------------------------------------------------------------------------------------
# `set_light` and its `light`: the words a look may be given in, and what is refused.
# ------------------------------------------------------------------------------------------------

LOUNGE = {"area": "lounge"}


def _set_light(**light: object) -> dict[str, object]:
    return {"action": "set_light", "targets": LOUNGE, "light": light, "idempotency_key": "turn-10"}


@pytest.mark.parametrize(
    ("light", "look"),
    [
        ({"brightness": 30}, LightLook(brightness=30)),
        ({"color_temp": 2700}, LightLook(color_temp=2700)),
        ({"color_temp": "Warm"}, LightLook(color_temp=2700.0)),
        ({"color_temp": "cool"}, LightLook(color_temp=6500.0)),
        ({"color": "Dark Orange"}, LightLook(color=(255, 140, 0))),
        ({"color": "#FF8C00", "brightness": 0}, LightLook(brightness=0, color=(255, 140, 0))),
        (
            {"brightness": 25.5, "color_temp": "neutral", "color": "red"},
            LightLook(25.5, 4000.0, (255, 0, 0)),
        ),
    ],
)
def test_a_look_is_read_part_by_part_into_kelvin_and_red_green_blue(
    light: dict[str, object], look: LightLook
) -> None:
    request = parse_act(_set_light(**light))

    assert (request.kind, request.look) == (ActionKind.SET_LIGHT, look)
    assert (request.value, request.unit) == (None, None)


@pytest.mark.parametrize(
    ("arguments", "rule"),
    [
        pytest.param(
            {"action": "set_light", "targets": LOUNGE, "idempotency_key": "turn-10"},
            "arguments.light is required",
            id="set_light without a light",
        ),
        pytest.param(
            {**_set_light(color="red"), "value": 40},
            "arguments.value and unit do not go with set_light: use light",
            id="and a value",
        ),
        pytest.param(
            {**_set_light(color="red"), "action": "turn_on"},
            "arguments.light goes only with the action set_light",
            id="a light with another action",
        ),
        pytest.param(
            _set_light(), "arguments.light must hold brightness, color_temp or color", id="empty"
        ),
        pytest.param(
            _set_light(color="zzMARKERzz"),
            "arguments.light.color must be a colour name such as red, or #rrggbb",
            id="no colour",
        ),
        pytest.param(
            _set_light(color="black"),
            "arguments.light.color must be a colour name such as red, or #rrggbb",
            id="black",
        ),
        pytest.param(
            _set_light(color=[255, 0, 0]),
            "arguments.light.color must be a colour name such as red, or #rrggbb",
            id="a list",
        ),
        pytest.param(
            _set_light(color_temp="zzMARKERzz"),
            "arguments.light.color_temp must be kelvin, or one of: warm, neutral, cool",
            id="no warmth",
        ),
        pytest.param(
            _set_light(color_temp=float("nan")),
            "arguments.light.color_temp must be a finite number",
            id="nan",
        ),
        pytest.param(
            _set_light(brightness="50"),
            "arguments.light.brightness must be a finite number",
            id="a number as text",
        ),
        pytest.param(
            _set_light(colour="red"),
            "arguments.light accepts only: brightness, color_temp, color",
            id="a key of another spelling",
        ),
    ],
)
def test_a_look_that_is_not_one_is_refused_by_its_path_and_never_echoed(
    arguments: dict[str, object], rule: str
) -> None:
    with pytest.raises(InvalidValueError) as refusal:
        parse_act(arguments)

    assert str(refusal.value) == rule
    assert "zzMARKERzz" not in str(refusal.value)
