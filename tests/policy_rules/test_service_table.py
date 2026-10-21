"""The service table turns an action kind and a domain into one frozen service, or into nothing."""

from __future__ import annotations

import math
import string
from collections import Counter
from types import MappingProxyType

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from haso_house import service_table
from haso_house.domain import (
    HVAC_MODES,
    NEVER_SERVICE_DOMAINS,
    SCOPE_DOMAINS,
    SERVICE_DATA,
    ActionKind,
    DataField,
    EntityId,
    HouseService,
    JsonValue,
    ServiceCall,
)
from haso_house.service_table import PlannedService, domains_of, plan_service

# ------------------------------------------------------------------------------------------------
# The reviewed service table, written out by hand and independently of the code under test.
# ------------------------------------------------------------------------------------------------

K = ActionKind
S = HouseService

SUPPORTED: list[tuple[ActionKind, str, float | str | None, HouseService, dict[str, JsonValue]]] = [
    (K.TURN_ON, "light", None, S.LIGHT_TURN_ON, {}),
    (K.TURN_ON, "scene", None, S.SCENE_TURN_ON, {}),
    (K.TURN_OFF, "light", None, S.LIGHT_TURN_OFF, {}),
    (K.SET_BRIGHTNESS, "light", 35, S.LIGHT_TURN_ON, {"brightness_pct": 35.0}),
    (K.SET_TEMPERATURE, "climate", 20.5, S.CLIMATE_SET_TEMPERATURE, {"temperature": 20.5}),
    (K.SET_HVAC_MODE, "climate", "heat", S.CLIMATE_SET_HVAC_MODE, {"hvac_mode": "heat"}),
    (K.SET_VOLUME, "media_player", 40, S.MEDIA_VOLUME_SET, {"volume_level": 0.4}),
    (K.MUTE, "media_player", None, S.MEDIA_VOLUME_MUTE, {"is_volume_muted": True}),
    (K.UNMUTE, "media_player", None, S.MEDIA_VOLUME_MUTE, {"is_volume_muted": False}),
    (K.MEDIA_PLAY, "media_player", None, S.MEDIA_PLAY, {}),
    (K.MEDIA_PAUSE, "media_player", None, S.MEDIA_PAUSE, {}),
    (K.MEDIA_STOP, "media_player", None, S.MEDIA_STOP, {}),
    (K.MEDIA_NEXT, "media_player", None, S.MEDIA_NEXT, {}),
    (K.MEDIA_PREVIOUS, "media_player", None, S.MEDIA_PREVIOUS, {}),
    (K.OPEN, "cover", None, S.COVER_OPEN, {}),
    (K.CLOSE, "cover", None, S.COVER_CLOSE, {}),
    (K.STOP, "cover", None, S.COVER_STOP, {}),
    (K.SET_POSITION, "cover", 50, S.COVER_SET_POSITION, {"position": 50.0}),
    (K.START, "vacuum", None, S.VACUUM_START, {}),
    (K.RETURN_TO_BASE, "vacuum", None, S.VACUUM_RETURN_TO_BASE, {}),
]
"""The whole reviewed table, with a value each kind accepts. Anything else is unsupported."""

LOOKED = {K.SET_LIGHT: "light"}
"""The kind `plan_look` plans, light by light, and the one domain it means: never `plan_service`."""

DATA_PAIRS = [(kind, domain) for kind, domain, _, _, data in SUPPORTED if data]
"""The rows that carry service data, which is where a range or a field name can be got wrong."""

PLAIN_PAIRS = [(kind, domain) for kind, domain, _, _, data in SUPPORTED if not data]
"""The rows whose service takes no data at all."""


# ------------------------------------------------------------------------------------------------
# The service table turns an action kind and a domain into one frozen service, or into nothing.
# ------------------------------------------------------------------------------------------------

VALUE_FOR_KIND: dict[ActionKind, float | str | None] = {
    kind: value for kind, _, value, _, _ in SUPPORTED
}

DOMAINS = sorted(
    {service.domain for service in HouseService}
    | NEVER_SERVICE_DOMAINS
    | {"switch", "fan", "binary_sensor", "sensor", "person", "input_boolean", "humidifier", ""}
)


@pytest.mark.parametrize(("kind", "domain", "value", "service", "data"), SUPPORTED)
def test_each_supported_pair_becomes_its_service_with_home_assistants_field_names(
    kind: ActionKind,
    domain: str,
    value: float | str | None,
    service: HouseService,
    data: dict[str, JsonValue],
) -> None:
    planned = plan_service(kind, domain, value, None)

    assert planned is not None
    assert planned == PlannedService(service, data)
    assert ServiceCall(service, (EntityId(f"{domain}.elm_target"),), planned.data).data == data


def test_every_kind_and_domain_maps_into_the_frozen_table_or_to_nothing() -> None:
    supported: set[tuple[ActionKind, str]] = set()
    for kind in ActionKind:
        for domain in DOMAINS:
            planned = plan_service(kind, domain, VALUE_FOR_KIND.get(kind), None)
            if planned is not None:
                assert isinstance(planned.service, HouseService)
                assert planned.service.domain == domain
                supported.add((kind, domain))

    assert supported == {(kind, domain) for kind, domain, _, _, _ in SUPPORTED}
    served = {kind for kind, _ in supported} | set(LOOKED)
    assert served == set(ActionKind), "a kind no domain serves"


def test_the_domains_a_described_request_can_mean_are_exactly_the_rows_of_its_kind() -> None:
    # The resolver counts and targets only entities of these domains: were the two to drift, a
    # lamp's sibling sensor would count towards the entity caps, or a real target be missed.
    for kind in ActionKind:
        rows = {domain for row, domain, _, _, _ in SUPPORTED if row is kind}
        assert domains_of(kind) == rows | ({LOOKED[kind]} if kind in LOOKED else set())
    assert domains_of(K.TURN_ON) == {"light", "scene"}  # never a script, a switch or a sensor
    assert domains_of(K.SET_LIGHT) == {"light"}


def test_a_look_is_never_planned_as_one_value() -> None:
    # A look is planned light by light, for what each light takes: `plan_look`, never this.
    for domain in DOMAINS:
        for value in (None, 40, "red"):
            assert plan_service(K.SET_LIGHT, domain, value, None) is None


def test_no_kind_lands_in_a_never_service_domain() -> None:
    for domain in sorted(NEVER_SERVICE_DOMAINS):
        for kind in ActionKind:
            value = VALUE_FOR_KIND.get(kind)
            assert plan_service(kind, domain, value, None) is None, (kind, domain)


def test_act_can_never_yield_a_script_call() -> None:
    for kind in ActionKind:
        assert plan_service(kind, "script", VALUE_FOR_KIND.get(kind), None) is None


def test_the_domains_a_scope_may_name_are_exactly_the_ones_act_can_plan_a_service_for() -> None:
    # clients.yaml refuses any other domain: a scope naming it (scripts included) grants nothing.
    assert {domain for _, domain, _, _, _ in SUPPORTED} == SCOPE_DOMAINS


@pytest.mark.parametrize(("percent", "level"), [(0, 0.0), (33, 0.33), (100, 1.0)])
def test_a_volume_in_percent_becomes_a_volume_level_between_zero_and_one(
    percent: float, level: float
) -> None:
    planned = plan_service(K.SET_VOLUME, "media_player", percent, "%")

    assert planned is not None
    assert planned.data == {"volume_level": level}


@pytest.mark.parametrize(
    ("kind", "domain", "value"),
    [
        (K.SET_BRIGHTNESS, "light", 100.5),
        (K.SET_BRIGHTNESS, "light", -1),
        (K.SET_VOLUME, "media_player", 101),
        (K.SET_VOLUME, "media_player", -5e-324),  # divides to -0.0, which a 0..1 check lets through
        (K.SET_POSITION, "cover", 150),
        (K.SET_TEMPERATURE, "climate", 121),
        (K.SET_TEMPERATURE, "climate", -31),
        (K.SET_TEMPERATURE, "climate", math.nan),
        (K.SET_TEMPERATURE, "climate", math.inf),
        (K.SET_TEMPERATURE, "climate", 10**400),
    ],
)
def test_a_value_outside_its_fields_range_is_unsupported_and_never_an_exception(
    kind: ActionKind, domain: str, value: float
) -> None:
    assert plan_service(kind, domain, value, None) is None


@pytest.mark.parametrize(
    ("kind", "domain", "value"),
    [
        (K.SET_TEMPERATURE, "climate", None),
        # A number written as text is not parsed: it would have skipped the clamps.
        (K.SET_TEMPERATURE, "climate", "21"),
        (K.SET_VOLUME, "media_player", "100"),
        (K.SET_BRIGHTNESS, "light", True),
        (K.SET_HVAC_MODE, "climate", "sauna"),
        (K.SET_HVAC_MODE, "climate", 3),
        (K.SET_HVAC_MODE, "climate", None),
    ],
)
def test_a_missing_or_mistyped_value_is_unsupported(
    kind: ActionKind, domain: str, value: float | str | None
) -> None:
    assert plan_service(kind, domain, value, None) is None


@pytest.mark.parametrize(
    ("said", "word"),
    [
        ("Heat", "heat"),
        (" fan only ", "fan_only"),
        ("fan-only", "fan_only"),
    ],
)
def test_a_climate_mode_is_sent_as_home_assistants_own_word(said: str, word: str) -> None:
    planned = plan_service(K.SET_HVAC_MODE, "climate", said, None)

    assert planned is not None
    assert planned.data == {"hvac_mode": word}


@pytest.mark.parametrize("unit", [None, "", " ", "%", "percent", "Percent", " pct "])
def test_a_percentage_may_be_given_with_any_spelling_of_percent_or_with_no_unit(
    unit: str | None,
) -> None:
    assert plan_service(K.SET_POSITION, "cover", 30, unit) is not None


@pytest.mark.parametrize("unit", ["°C", "\N{DEGREE CELSIUS}", "celsius", "°F", "F", "degrees"])
def test_a_set_point_may_name_a_temperature_unit_and_is_never_converted(unit: str) -> None:
    # The table does not know which scale the house uses: a named scale is taken to be its own.
    planned = plan_service(K.SET_TEMPERATURE, "climate", 20, unit)

    assert planned is not None
    assert planned.data == {"temperature": 20.0}


@pytest.mark.parametrize(
    ("kind", "domain", "unit"),
    [
        (K.SET_TEMPERATURE, "climate", "%"),
        (K.SET_TEMPERATURE, "climate", "K"),
        (K.SET_BRIGHTNESS, "light", "lux"),
        (K.SET_VOLUME, "media_player", "dB"),
        (K.SET_POSITION, "cover", "°C"),
    ],
)
def test_a_unit_of_another_dimension_is_unsupported_rather_than_reinterpreted(
    kind: ActionKind, domain: str, unit: str
) -> None:
    assert plan_service(kind, domain, 20, unit) is None


def test_a_value_sent_with_a_kind_that_takes_none_is_never_forwarded() -> None:
    planned = plan_service(K.TURN_ON, "light", 80, "%")

    assert planned == PlannedService(HouseService.LIGHT_TURN_ON, {})


def test_a_service_that_grew_a_second_data_key_is_sent_only_the_key_its_row_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    widened = dict(SERVICE_DATA)
    widened[S.MEDIA_VOLUME_SET] = MappingProxyType(
        {"volume_level": DataField(0, 1), "announce": DataField(flag=True, required=False)}
    )
    monkeypatch.setattr(service_table, "SERVICE_DATA", widened)

    assert plan_service(K.SET_VOLUME, "media_player", 40, None) == PlannedService(
        S.MEDIA_VOLUME_SET, {"volume_level": 0.4}
    )


def test_a_row_whose_field_the_service_data_no_longer_lists_plans_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The two tables drift apart only into a refusal, never into a key Home Assistant reads.
    renamed = dict(SERVICE_DATA)
    renamed[S.MEDIA_VOLUME_SET] = MappingProxyType({"level": DataField(0, 1)})
    monkeypatch.setattr(service_table, "SERVICE_DATA", renamed)

    assert plan_service(K.SET_VOLUME, "media_player", 40, None) is None


def test_a_kind_that_cannot_supply_a_key_its_service_now_requires_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stricter = dict(SERVICE_DATA)
    stricter[S.LIGHT_TURN_OFF] = MappingProxyType({"transition": DataField(0, 10)})
    monkeypatch.setattr(service_table, "SERVICE_DATA", stricter)

    assert plan_service(K.TURN_OFF, "light", None, None) is None


# ------------------------------------------------------------------------------------------------
# Property tests: whatever the service table answers is a valid call of the frozen table.
# ------------------------------------------------------------------------------------------------

# Derandomised and without an example database: the run is the same everywhere and writes nothing.
PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

KNOWN_DOMAINS = sorted({service.domain for service in HouseService} | NEVER_SERVICE_DOMAINS)
DOMAIN_ALPHABET = string.ascii_lowercase + string.digits + "_"

PERCENT_PAIRS = [
    (K.SET_BRIGHTNESS, "light"),
    (K.SET_VOLUME, "media_player"),
    (K.SET_POSITION, "cover"),
]
NUMERIC_PAIRS = [*PERCENT_PAIRS, (K.SET_TEMPERATURE, "climate")]
WORDED_PAIRS = sorted(set(DATA_PAIRS) - set(NUMERIC_PAIRS))
NUMERIC_FIELDS = ("brightness_pct", "volume_level", "position", "temperature")

type Request = tuple[tuple[ActionKind, str], float | str | None, str | None]
"""(kind, domain), value and unit."""

numbers = st.one_of(
    st.floats(min_value=-50, max_value=150),
    st.integers(min_value=-50, max_value=150),
    st.sampled_from([0, 100, -30, 120, -0.0, 1e-9, -1e-9, 100.000001, 120.5, -30.5, 101, -1]),
    st.floats(allow_nan=True, allow_infinity=True),
    st.sampled_from([10**400, -(10**400)]),
)
words = st.one_of(
    st.sampled_from(sorted(HVAC_MODES)),
    st.sampled_from(["Heat", " fan only ", "fan-only", "sauna", "35", ""]),
    st.text(max_size=12),
)
values = st.one_of(numbers, words, st.none(), st.booleans())
likely_units = st.one_of(
    st.none(), st.sampled_from(["", "%", "percent", " PCT ", "°C", "°F", "degrees", "celsius"])
)
units = st.one_of(likely_units, st.sampled_from(["K", "lux", "dB", "kg"]), st.text(max_size=6))
any_pairs = st.tuples(
    st.sampled_from(sorted(K)),
    st.one_of(
        st.sampled_from(KNOWN_DOMAINS), st.text(alphabet=DOMAIN_ALPHABET, min_size=1, max_size=12)
    ),
)

# Four ways to aim: a number at a row that carries one (where a range can be got wrong), anything
# at a row that carries a word or a flag, anything at a row that carries nothing, and anything at
# any kind and any domain. Each is run on its own, because a single mixed strategy hardly ever
# gets as far as a plan that carries data.
numeric = st.tuples(st.sampled_from(NUMERIC_PAIRS), numbers, likely_units)
worded = st.tuples(st.sampled_from(WORDED_PAIRS), values, units)
plain = st.tuples(st.sampled_from(PLAIN_PAIRS), values, units)
roaming = st.tuples(any_pairs, values, units)

NUMERIC_FLOORS = {"planned": 60, "refused": 150} | dict.fromkeys(NUMERIC_FIELDS, 10)
WORDED_FLOORS = {"planned": 150, "refused": 40, "hvac_mode": 10, "is_volume_muted": 100}


@pytest.mark.parametrize(
    ("requests", "floors"),
    [
        (numeric, NUMERIC_FLOORS),
        (worded, WORDED_FLOORS),
        (plain, {"planned": 300}),
        (roaming, {"refused": 200}),
    ],
    ids=["a-number-for-a-numeric-row", "a-worded-row", "a-row-without-data", "anything-at-all"],
)
def test_whatever_the_table_answers_constructs_a_valid_service_call(
    requests: st.SearchStrategy[Request], floors: dict[str, int]
) -> None:
    reached: Counter[str] = Counter()

    @PROPERTY
    @given(request=requests)
    def whatever_is_planned_is_a_valid_call(request: Request) -> None:
        (kind, domain), value, unit = request

        planned = plan_service(kind, domain, value, unit)

        if planned is None:
            reached["refused"] += 1
            return
        assert planned.service is not HouseService.SCRIPT_TURN_ON
        assert planned.service.domain == domain
        assert domain not in NEVER_SERVICE_DOMAINS
        assert set(planned.data) <= set(SERVICE_DATA[planned.service])
        # The constructor re-checks every key and range, and raises if the table got one wrong.
        call = ServiceCall(planned.service, (EntityId(f"{domain}.elm_target"),), planned.data)
        assert call.data == planned.data
        reached["planned"] += 1
        reached.update(planned.data.keys())

    whatever_is_planned_is_a_valid_call()

    # A property that never gets as far as a plan, or as a refusal, proves nothing about either.
    assert {name: reached[name] for name in floors if reached[name] < floors[name]} == {}


@PROPERTY
@given(pair=st.sampled_from(PLAIN_PAIRS), value=values, unit=units)
def test_a_row_without_data_is_planned_whatever_comes_with_it_and_forwards_none_of_it(
    pair: tuple[ActionKind, str], value: float | str | None, unit: str | None
) -> None:
    kind, domain = pair

    planned = plan_service(kind, domain, value, unit)

    assert planned is not None
    assert planned.data == {}


@PROPERTY
@given(pair=st.sampled_from(PERCENT_PAIRS), percent=st.floats(min_value=0, max_value=100))
def test_every_percentage_inside_the_range_is_planned_inside_its_fields_range(
    pair: tuple[ActionKind, str], percent: float
) -> None:
    kind, domain = pair

    planned = plan_service(kind, domain, percent, "%")

    assert planned is not None
    ((key, sent),) = planned.data.items()
    assert SERVICE_DATA[planned.service][key].accepts(sent)


@PROPERTY
@given(pair=st.sampled_from(PERCENT_PAIRS), number=st.floats(allow_nan=True, allow_infinity=True))
def test_a_number_outside_zero_to_one_hundred_is_never_planned_as_a_percentage(
    pair: tuple[ActionKind, str], number: float
) -> None:
    assume(not 0 <= number <= 100)
    kind, domain = pair

    assert plan_service(kind, domain, number, None) is None


@PROPERTY
@given(degrees=st.floats(allow_nan=True, allow_infinity=True))
def test_a_set_point_is_planned_exactly_when_it_is_inside_the_sanity_range(
    degrees: float,
) -> None:
    planned = plan_service(ActionKind.SET_TEMPERATURE, "climate", degrees, None)

    field = SERVICE_DATA[HouseService.CLIMATE_SET_TEMPERATURE]["temperature"]
    assert (planned is not None) == (field.low <= degrees <= field.high)
