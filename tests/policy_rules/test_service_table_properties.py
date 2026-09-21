"""Property tests: whatever the service table answers is a valid call of the frozen table."""

from __future__ import annotations

import string
from collections import Counter

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from haso_house.domain.actions import ActionKind
from haso_house.domain.ids import EntityId
from haso_house.domain.never import NEVER_SERVICE_DOMAINS
from haso_house.domain.services import HVAC_MODES, SERVICE_DATA, HouseService, ServiceCall
from haso_house.service_table import plan_service
from tests.policy_rules.reviewed_table import DATA_PAIRS, PLAIN_PAIRS

# Derandomised and without an example database: the run is the same everywhere and writes nothing.
PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

K = ActionKind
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

type Request = tuple[tuple[ActionKind, str], float | str | None, str | None, str | None]
"""(kind, domain), value, unit and the house's temperature unit."""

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
house_units = st.sampled_from([None, None, "°C", "°F", "K"])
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
numeric = st.tuples(st.sampled_from(NUMERIC_PAIRS), numbers, likely_units, house_units)
worded = st.tuples(st.sampled_from(WORDED_PAIRS), values, units, house_units)
plain = st.tuples(st.sampled_from(PLAIN_PAIRS), values, units, house_units)
roaming = st.tuples(any_pairs, values, units, house_units)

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
        (kind, domain), value, unit, house_unit = request

        planned = plan_service(kind, domain, value, unit, house_temperature_unit=house_unit)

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
@given(pair=st.sampled_from(PLAIN_PAIRS), value=values, unit=units, house_unit=house_units)
def test_a_row_without_data_is_planned_whatever_comes_with_it_and_forwards_none_of_it(
    pair: tuple[ActionKind, str],
    value: float | str | None,
    unit: str | None,
    house_unit: str | None,
) -> None:
    kind, domain = pair

    planned = plan_service(kind, domain, value, unit, house_temperature_unit=house_unit)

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
@given(percent=st.floats(min_value=0, max_value=100))
def test_a_volume_level_is_always_the_hundredth_of_the_percentage(percent: float) -> None:
    planned = plan_service(ActionKind.SET_VOLUME, "media_player", percent, None)

    assert planned is not None
    assert planned.data == {"volume_level": percent / 100}
    assert 0 <= percent / 100 <= 1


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
