"""policy.yaml parses into a `PolicyDocument`: the example file, clamps, NEVER, `policy.loaded`."""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
import yaml

from haso_house.domain import (
    BUILT_IN_NEVER,
    SERVICE_DATA,
    ActionKind,
    ClampKind,
    EntityId,
    EntityLimits,
    EntityRef,
    HouseService,
    LabelId,
    LocationConfig,
    ManyWithoutWitness,
    NeverRule,
    NeverRules,
    NumericClamp,
    PolicyDocument,
    Routine,
    RoutineId,
    RoutineNames,
    SoftConfirmPolicy,
    SpokenConfig,
    SpokenLanguage,
    WeatherConfig,
)
from haso_house.policy import PolicyDocumentError, PolicyDocumentParser, parse_policy
from haso_house.ports import LogEvent, LogLevel
from haso_house.testing import (
    DOOR_RELEASE,
    ELM_LOCATION,
    ELM_WEATHER,
    Elm,
    FakeClock,
    RecordingTelemetry,
    elm_policy,
    elm_snapshot,
)
from tests.policy_document_reach.policy_files import SECRET, broken, refusal_of

# ------------------------------------------------------------------------------------------------
# The policy.yaml parser: what a valid file becomes, and that a file can only add to NEVER.
# ------------------------------------------------------------------------------------------------

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "elm_policy.yaml"
SNAPSHOT = elm_snapshot(FakeClock())
STUDY_HATCH = SNAPSHOT.entities[EntityId("cover.study_hatch")]
LOUNGE_BLIND = SNAPSHOT.entities[Elm.lounge_blind]
FRONT_DOOR = SNAPSHOT.entities[Elm.front_door]


def elm_policy_file() -> dict[str, object]:
    """The documented example file, as a YAML loader hands it over."""
    return cast("dict[str, object]", yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))


def test_the_documented_example_file_parses_into_the_elm_cottage_policy() -> None:
    assert parse_policy(elm_policy_file()) == elm_policy()


def test_a_file_with_only_a_serial_is_the_empty_policy_with_the_documented_defaults() -> None:
    document = parse_policy({"serial": 1})

    assert document == PolicyDocument(serial=1)
    assert document.soft_confirm == SoftConfirmPolicy(True, True)
    assert document.challenge_ttl_s == 45.0
    assert document.limits == EntityLimits(key_alone_max_entities=6, witness_max_entities=12)


def test_any_mapping_will_do_not_only_a_dict() -> None:
    assert parse_policy(MappingProxyType(elm_policy_file())) == elm_policy()


def test_every_criterion_of_a_never_rule_is_carried_over() -> None:
    rule = {
        "id": "elm.shutters",
        "domain": "cover",
        "device_classes": ["shutter", "awning"],
        "label": "street_side",
        "platform": "zha",
        "unique_id": "elm-shutter-1",
    }

    document = parse_policy({"serial": 2, "never": [rule]})

    assert document.never == (
        NeverRule(
            "elm.shutters",
            domain="cover",
            device_classes=frozenset({"shutter", "awning"}),
            label=LabelId("street_side"),
            platform="zha",
            unique_id="elm-shutter-1",
        ),
    )


def test_a_clamp_can_be_pinned_to_one_entity_and_need_not_have_a_stated_maximum() -> None:
    clamp = {
        "id": "elm.bedroom_heating",
        "action": "set_temperature",
        "min": 15.5,
        "max": 19,
        "entity": {"domain": "climate", "platform": "demo", "unique_id": "elm-bedroom-thermostat"},
    }

    document = parse_policy({"serial": 2, "clamps": [clamp]})

    assert document.clamps == (
        NumericClamp(
            "elm.bedroom_heating",
            ClampKind.SET_TEMPERATURE,
            15.5,
            19.0,
            stated_maximum=None,
            entity=EntityRef("climate", "demo", "elm-bedroom-thermostat"),
        ),
    )


def test_soft_confirmation_triggers_and_the_deadline_can_be_set() -> None:
    document = parse_policy(
        {"serial": 2, "soft_confirm": {"when_media_playing": False}, "challenge_ttl_s": 60}
    )

    assert document.soft_confirm == SoftConfirmPolicy(True, when_media_playing=False)
    assert document.challenge_ttl_s == 60.0


def test_a_routine_may_say_in_one_line_of_any_language_what_it_does_and_need_not() -> None:
    script = {"domain": "script", "platform": "script", "unique_id": "elm-goodnight"}
    words = (
        "Alle Lichter aus, Heizung auf 16\u00a0°C, la lampe du couloir en veille\u202f: bonne nuit!"
    )
    longest = words.ljust(100, ".")
    routines = [
        {"id": "goodnight", "script": script, "say": "Good night.", "about": longest},
        {"id": "siesta", "script": script, "say": "Sleep well."},
    ]

    document = parse_policy({"serial": 2, "routines": routines})

    assert document.routines == (
        Routine(RoutineId("goodnight"), EntityRef(**script), "Good night.", about=longest),
        Routine(RoutineId("siesta"), EntityRef(**script), "Sleep well."),
    )
    assert len(longest) == 100


def test_a_routine_may_be_named_by_up_to_eight_phrases_of_any_language_and_need_not() -> None:
    script = {"domain": "script", "platform": "script", "unique_id": "elm-goodnight"}
    phrases = [
        "time for bed",
        "We\u2019re off to bed!",
        "Gute Nacht",
        "\u304a\u3084\u3059\u307f\u306a\u3055\u3044",
        "lights out, everyone",
        "Good night",  # its id said as words: within one routine a repeat is only redundant
        "nap time 2",
        "x" * 60,
    ]
    routines: list[dict[str, object]] = [
        {"id": "goodnight", "script": script, "say": "Good night.", "phrases": phrases},
        {"id": "siesta", "script": script, "say": "Sleep well.", "phrases": []},
    ]

    document = parse_policy({"serial": 2, "routines": routines})

    assert document.routines == (
        Routine(RoutineId("goodnight"), EntityRef(**script), "Good night.", phrases=tuple(phrases)),
        Routine(RoutineId("siesta"), EntityRef(**script), "Sleep well."),
    )


def test_a_routine_may_ask_one_line_of_any_language_before_every_run_and_need_not() -> None:
    script = {"domain": "script", "platform": "script", "unique_id": "elm-restart-home-assistant"}
    question = "Restart Home Assistant? The house will be offline for a minute or two."
    longest = "Wirklich neu starten? ¿Seguro? 本当に\uff1f ".ljust(100, "?")
    routines: list[dict[str, object]] = [
        {"id": "restart_home_assistant", "script": script, "say": "Restarting.", "ask": question},
        {"id": "restart_now", "script": script, "say": "Restarting.", "ask": longest},
        {"id": "nap", "script": script, "say": "Sleep well.", "key_alone": True},
    ]

    document = parse_policy({"serial": 2, "routines": routines})

    ref = EntityRef(**script)
    assert document.routines == (
        Routine(RoutineId("restart_home_assistant"), ref, "Restarting.", ask=question),
        Routine(RoutineId("restart_now"), ref, "Restarting.", ask=longest),
        Routine(RoutineId("nap"), ref, "Sleep well.", key_alone=True),
    )
    assert len(longest) == 100
    assert document.routines[2].ask is None, "a routine without one asks nothing of its own"


def test_two_routines_whose_ids_say_no_word_both_load_and_no_sentence_names_either() -> None:
    # An id of `_ . + -` alone is said as nothing, so it shares no name with another such id: the
    # file is held to the rule `RoutineNames` keeps, which leaves both out.
    script = {"domain": "script", "platform": "script", "unique_id": "elm-goodnight"}
    routines = [{"id": routine_id, "script": script, "say": "Done."} for routine_id in ("_", "+.-")]

    document = parse_policy({"serial": 2, "routines": routines})

    assert [routine.routine_id for routine in document.routines] == ["_", "+.-"]
    assert dict(RoutineNames.of(document.routines).by_key) == {}


@pytest.mark.parametrize(
    ("written", "limits"),
    [
        ({"key_alone_max_entities": 4}, EntityLimits(4, 12)),
        ({"witness_max_entities": 20}, EntityLimits(6, 20)),
        ({"key_alone_max_entities": 1, "witness_max_entities": 1}, EntityLimits(1, 1)),
        ({"key_alone_max_entities": 32, "witness_max_entities": 64}, EntityLimits(32, 64)),
    ],
)
def test_the_owner_chooses_how_many_entities_one_call_may_touch(
    written: dict[str, int], limits: EntityLimits
) -> None:
    assert parse_policy({"serial": 2, "limits": written}).limits == limits


@pytest.mark.parametrize(
    ("written", "meant"),
    [
        ({}, ManyWithoutWitness.ASK),
        ({"many_without_witness": "ask"}, ManyWithoutWitness.ASK),
        ({"many_without_witness": "refuse"}, ManyWithoutWitness.REFUSE),
    ],
)
def test_the_owner_says_whether_many_at_once_is_asked_about_or_refused(
    written: dict[str, str], meant: ManyWithoutWitness
) -> None:
    assert parse_policy({"serial": 2, "limits": written}).limits.many_without_witness is meant


@pytest.mark.parametrize("written", ["Ask", "confirm", "", True])  # `yes` is True to YAML
def test_any_other_word_than_ask_or_refuse_is_refused_by_its_key(written: object) -> None:
    error = refusal_of(broken(("limits", "many_without_witness"), written))

    assert error.path == "limits.many_without_witness"
    assert error.problem in ("must be `ask` or `refuse`", TEXT_PROBLEM, "must not be empty")


TEXT_PROBLEM = "must be text (quote it if it looks like a number)"
ALONE, MOST = "limits.key_alone_max_entities", "limits.witness_max_entities"
WHOLE = "must be a whole number"
FOLLOWS = "must be at least key_alone_max_entities and at most 64 (12 when not written)"


@pytest.mark.parametrize(
    ("written", "path", "problem"),
    [
        ({"key_alone_max_entities": 0}, ALONE, "must be 1 to 32"),
        ({"key_alone_max_entities": 33, "witness_max_entities": 64}, ALONE, "must be 1 to 32"),
        ({"witness_max_entities": 65}, MOST, FOLLOWS),
        ({"witness_max_entities": 5}, MOST, FOLLOWS),  # below the key-alone cap of 6
        ({"key_alone_max_entities": 16}, MOST, FOLLOWS),  # the witness cap stayed at 12
        ({"key_alone_max_entities": "6"}, ALONE, WHOLE),
        ({"key_alone_max_entities": True}, ALONE, WHOLE),
        ({"witness_max_entities": 12.0}, MOST, WHOLE),
    ],
)
def test_a_cap_outside_its_bounds_is_refused_by_its_key_and_its_bound(
    written: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(("limits",), written))

    assert (error.path, error.problem) == (path, problem)


HOME = {"domain": "weather", "platform": "met", "unique_id": "elm-home"}


def test_with_no_weather_key_there_is_no_weather_and_with_one_its_days_are_utc_unless_said() -> (
    None
):
    assert parse_policy({"serial": 2}).weather is None
    assert parse_policy({"serial": 2, "weather": {"entity": HOME}}).weather == WeatherConfig(
        EntityRef("weather", "met", "elm-home"), timezone="UTC"
    )
    written = {"entity": HOME, "timezone": "Europe/London"}
    assert parse_policy({"serial": 2, "weather": written}).weather == ELM_WEATHER


@pytest.mark.parametrize(
    ("written", "path", "problem"),
    [
        ({}, "weather.entity", "is required"),
        ({"entity": "weather.home"}, "weather.entity", "must be a mapping"),
        ({"entity": HOME | {"domain": "sensor"}}, "weather.entity.domain", "must be `weather`"),
        (
            {"entity": {"domain": "weather", "platform": "met"}},
            "weather.entity.unique_id",
            "is required",
        ),
        ({"entity": HOME, "timezone": SECRET}, "weather.timezone", "must be an IANA time zone"),
        # Not a name the lookup can even search for: it fails in another way, and reads the same.
        (
            {"entity": HOME, "timezone": f"../{SECRET}"},
            "weather.timezone",
            "must be an IANA time zone",
        ),
        ("weather.home", "weather", "must be a mapping"),
    ],
)
def test_a_weather_key_that_names_no_weather_entity_or_no_zone_is_refused_by_its_path(
    written: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(("weather",), written))

    assert (error.path, error.problem) == (path, problem)


def test_with_no_location_key_the_house_is_nowhere_and_with_one_two_decimals_unless_said() -> None:
    assert parse_policy({"serial": 2}).location is None
    assert parse_policy({"serial": 2, "location": {}}).location == LocationConfig(2, None)
    written = {"decimals": 2, "place": "Elmford, Westshire"}
    assert parse_policy({"serial": 2, "location": written}).location == ELM_LOCATION
    assert parse_policy({"serial": 2, "location": {"decimals": 0}}).location == LocationConfig(0)


def test_a_bare_location_key_is_refused_with_how_to_take_the_defaults() -> None:
    # YAML reads `location:` with nothing under it as null: "on, with the defaults" to one owner,
    # its keys commented out to another. Read as absent, it left the tool off without a word.
    error = refusal_of(broken(("location",), None))

    assert (error.path, error.problem) == (
        "location",
        "must be a mapping: write `{}` to take the defaults, or leave the key out",
    )


@pytest.mark.parametrize(
    "key",
    [("clamps", 0, "entity"), ("routines", 0, "ask"), ("weather",), ("agent_scenes",)],
    ids=["a clamp for every entity", "a routine that no longer asks", "no weather", "no scenes"],
)
def test_a_key_with_nothing_after_it_is_never_read_as_left_out(key: tuple[str | int, ...]) -> None:
    # What is left of `entity:` once the lines under it are commented out. Read as absent, a clamp
    # for one heater set the limit of every heater, and a routine ran without its question.
    error = refusal_of(broken(key, None))

    assert error.path.endswith(str(key[-1]))
    assert error.problem == "has nothing after it: write its value, or leave the key out"


def test_spoken_forms_are_british_english_unless_said_and_their_zone_only_where_written() -> None:
    assert parse_policy({"serial": 2}).spoken == SpokenConfig(SpokenLanguage.EN_GB, None)
    assert parse_policy({"serial": 2, "spoken": {}}).spoken == SpokenConfig()
    written = {"language": "en-GB", "timezone": "Europe/London"}
    assert parse_policy({"serial": 2, "spoken": written}).spoken == elm_policy().spoken
    off = parse_policy({"serial": 2, "spoken": {"language": "none"}}).spoken
    assert off == SpokenConfig(language=None)


@pytest.mark.parametrize(
    ("written", "path", "problem"),
    [
        ({"language": "en-US"}, "spoken.language", "must be `en-GB` or `none`"),
        ({"language": SECRET}, "spoken.language", "must be `en-GB` or `none`"),
        # YAML 1.1 reads a bare `off` as false: no language, and not the word for none either.
        (
            {"language": False},
            "spoken.language",
            "must be text (quote it if it looks like a number)",
        ),
        ({"timezone": SECRET}, "spoken.timezone", "must be an IANA time zone"),
        ({"timezone": f"../{SECRET}"}, "spoken.timezone", "must be an IANA time zone"),
        ({"timezone": ""}, "spoken.timezone", "must not be empty"),
        (
            None,
            "spoken",
            "must be a mapping: write `{}` to take the defaults, or leave the key out",
        ),
        ("en-GB", "spoken", "must be a mapping"),
    ],
)
def test_a_spoken_key_with_a_language_or_a_zone_it_cannot_say_is_refused_by_its_path(
    written: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(("spoken",), written))

    assert (error.path, error.problem) == (path, problem)


PLACE_RULE = (
    "must be one printable line of 1 to 100 characters, one space between words and none at "
    "either end"
)


@pytest.mark.parametrize(
    ("written", "path", "problem"),
    [
        ({"decimals": -1}, "location.decimals", "must be 0 to 5"),
        ({"decimals": 6}, "location.decimals", "must be 0 to 5"),
        ({"decimals": 2.5}, "location.decimals", "must be a whole number"),
        ({"decimals": True}, "location.decimals", "must be a whole number"),
        ({"decimals": "2"}, "location.decimals", "must be a whole number"),
        ({"place": ""}, "location.place", "must not be empty"),
        ({"place": f"{SECRET}\nand then some"}, "location.place", PLACE_RULE),
        ({"place": f"  {SECRET}"}, "location.place", PLACE_RULE),
        ({"place": SECRET * 10}, "location.place", PLACE_RULE),
        ({"place": 7}, "location.place", "must be text (quote it if it looks like a number)"),
        ("Elmford", "location", "must be a mapping"),
    ],
)
def test_a_location_key_with_a_rounding_or_a_place_it_cannot_keep_is_refused_by_its_path(
    written: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(("location",), written))

    assert (error.path, error.problem) == (path, problem)


@pytest.mark.parametrize(
    "never_section",
    [
        pytest.param(None, id="no never section"),
        pytest.param([], id="an empty never section"),
        pytest.param(
            [{"id": "elm.door_release", "domain": "light", "platform": "intercom"}],
            id="additions",
        ),
        pytest.param(
            [{"id": "elm.locks", "domain": "lock", "platform": "no_such_platform"}],
            id="a narrower rule for a built-in domain",
        ),
    ],
)
def test_no_policy_file_can_shorten_the_never_list(never_section: list[object] | None) -> None:
    file: dict[str, object] = {"serial": 9}
    if never_section is not None:
        file["never"] = never_section

    rules = NeverRules.with_additions(parse_policy(file).never)

    assert rules.rules[: len(BUILT_IN_NEVER)] == BUILT_IN_NEVER
    front_door, hatch = rules.match(FRONT_DOOR), rules.match(STUDY_HATCH)
    assert front_door is not None
    assert front_door.rule_id == "builtin.lock"
    assert STUDY_HATCH.device_class is None
    assert hatch is not None
    assert hatch.rule_id == "builtin.entry_cover"
    assert rules.match(LOUNGE_BLIND) is None


@pytest.mark.parametrize(
    "file",
    [
        {"serial": 9, "never_remove": ["builtin.lock"]},
        {"serial": 9, "allow": [{"domain": "lock"}]},
        {"serial": 9, "never": [{"id": "builtin.lock", "domain": "lock", "platform": "nothing"}]},
        {"serial": 9, "never": [{"id": "elm.covers", "domain": "cover", "unclassified": False}]},
        {"serial": 9, "never": [{"id": "elm.locks", "domain": "lock", "enabled": False}]},
    ],
    ids=["a removal key", "an allow key", "a built-in id", "unclassified", "a disabled rule"],
)
def test_a_file_that_tries_to_weaken_a_built_in_rule_is_refused_as_a_whole(
    file: dict[str, object],
) -> None:
    with pytest.raises(PolicyDocumentError):
        parse_policy(file)


def test_the_policys_own_never_pin_is_what_blocks_the_door_release() -> None:
    door_release = SNAPSHOT.entities[Elm.door_release]
    assert door_release.ref == DOOR_RELEASE

    with_pin = NeverRules.with_additions(parse_policy(elm_policy_file()).never)
    without_pin = NeverRules.with_additions(parse_policy({"serial": 7}).never)

    matched = with_pin.match(door_release)
    assert matched is not None
    assert matched.rule_id == "elm.door_release"
    assert without_pin.match(door_release) is None


# ------------------------------------------------------------------------------------------------
# Clamps: a clamp that could never apply, or never as the owner meant it, is refused.
#
# The consumer of the document takes the FIRST clamp of a target, and the frozen service table
# sends five clampable numbers only, each inside a fixed range. A clamp outside any of that would
# load, be counted in `policy.loaded`, and bound nothing.
# ------------------------------------------------------------------------------------------------

PERCENT = "must stay within 0..100, the range of its action"
DEGREES = "must stay within -30..120, the range of its action"
KELVIN = "must stay within 1000..10000, the range of its action"
ONE_OF = "must be one of set_brightness, set_color_temp, set_position, set_temperature, set_volume"
VOLUME = {"id": "elm.volume", "action": "set_volume", "min": 0, "max": 40, "stated_max": 60}
BEDROOM = {"domain": "climate", "platform": "demo", "unique_id": "elm-bedroom-thermostat"}


def clamp_file(*clamps: dict[str, Any]) -> dict[str, object]:
    return {"serial": 3, "clamps": list(clamps)}


@pytest.mark.parametrize(
    ("where", "value", "path", "problem"),
    [
        pytest.param(("clamps", 0, "min"), 22, "clamps[0].max", "must not be below min", id="min"),
        pytest.param(
            ("clamps", 0, "stated_max"),
            20,
            "clamps[0].stated_max",
            "must not be below max",
            id="stated_max below max",
        ),
        pytest.param(
            ("clamps", 0, "action"),
            SECRET,
            "clamps[0].action",
            ONE_OF,
            id="unknown action",
        ),
        pytest.param(
            ("clamps", 0, "max"), float("inf"), "clamps[0].max", "must be a finite number", id="inf"
        ),
        pytest.param(
            ("clamps", 0, "min"), float("nan"), "clamps[0].min", "must be a finite number", id="nan"
        ),
        pytest.param(("clamps", 0, "min"), "16", "clamps[0].min", "must be a number", id="text"),
        pytest.param(("clamps", 0, "max"), True, "clamps[0].max", "must be a number", id="bool"),
        pytest.param(
            ("clamps", 0, "entity", "domain"),
            "sensor",
            "clamps[0].entity.domain",
            "must be `climate`",
            id="pinned to an entity its action cannot target",
        ),
    ],
)
def test_a_broken_clamp_is_refused_with_its_path(
    where: tuple[str | int, ...], value: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(where, value))

    assert (error.path, error.problem) == (path, problem)


def any_clamp(kind: ActionKind) -> dict[str, object]:
    return clamp_file({"id": "elm.any", "action": kind.value, "min": 1, "max": 2})


@pytest.mark.parametrize(
    "kind", [ActionKind.TURN_ON, ActionKind.MUTE, ActionKind.SET_HVAC_MODE], ids=str
)
def test_an_action_that_takes_no_number_cannot_be_clamped(kind: ActionKind) -> None:
    # A switch, a toggle and a value that is a word: such a clamp could never apply. The five
    # numbers that CAN be clamped are each parsed at their widest, further down.
    error = refusal_of(any_clamp(kind))

    assert (error.path, error.problem) == (
        "clamps[0].action",
        "is not an action that takes a number",
    )


NIGHT = {"id": "elm.volume_night", "action": "set_volume", "min": 0, "max": 20}
HEATING = {"id": "elm.heating", "action": "set_temperature", "min": 16, "max": 21}
BEDROOM_NIGHT = {"id": "elm.bedroom", "action": "set_temperature", "min": 15, "max": 19}
BEDROOM_DAY = {"id": "elm.bedroom_day", "action": "set_temperature", "min": 15, "max": 21}
BOGUS = {"id": "elm.one", "action": "set_loudness", "min": 0, "max": 20}


@pytest.mark.parametrize(
    ("clamps", "path", "problem"),
    [
        # The owner appends a tighter night-time cap and believes it applies. It would not.
        pytest.param(
            (VOLUME, NIGHT), "clamps[1]", "repeats the target of clamps[0]", id="a general clamp"
        ),
        pytest.param(
            (HEATING, {**BEDROOM_NIGHT, "entity": BEDROOM}, {**BEDROOM_DAY, "entity": {**BEDROOM}}),
            "clamps[2]",
            "repeats the target of clamps[1]",
            id="a clamp pinned to the same entity",
        ),
        pytest.param(
            (BOGUS, {**BOGUS, "id": "elm.two"}),
            "clamps[0].action",
            ONE_OF,
            id="what is wrong with a clamp comes before the repeat it would also be",
        ),
    ],
)
def test_a_second_clamp_for_the_same_target_is_refused_because_the_first_would_win(
    clamps: tuple[dict[str, Any], ...], path: str, problem: str
) -> None:
    error = refusal_of(clamp_file(*clamps))

    assert (error.path, error.problem) == (path, problem)


def test_a_general_clamp_a_pinned_one_and_another_action_are_three_targets() -> None:
    study = {**BEDROOM, "unique_id": "elm-study-thermostat"}

    document = parse_policy(
        clamp_file(
            HEATING,
            {**BEDROOM_NIGHT, "entity": BEDROOM},
            {**BEDROOM_NIGHT, "id": "elm.study", "entity": study},
            VOLUME,
        )
    )

    assert [clamp.clamp_id for clamp in document.clamps] == [
        "elm.heating",
        "elm.bedroom",
        "elm.study",
        "elm.volume",
    ]


@pytest.mark.parametrize(
    ("clamp", "problem"),
    [
        pytest.param({"action": "set_volume", "min": 0, "max": 5000}, PERCENT, id="volume 5000"),
        pytest.param(
            {"action": "set_volume", "min": 0, "max": 40, "stated_max": 1e9}, PERCENT, id="stated"
        ),
        pytest.param({"action": "set_temperature", "min": -31, "max": 21}, DEGREES, id="too cold"),
        pytest.param({"action": "set_color_temp", "min": 900, "max": 6500}, KELVIN, id="candle"),
        pytest.param({"action": "set_color_temp", "min": 20, "max": 65}, KELVIN, id="percent"),
    ],
)
def test_bounds_no_call_could_ever_carry_are_refused(clamp: dict[str, Any], problem: str) -> None:
    # The reach list prints a clamp as THE bounds of a key; `0..5000` would be a lie. Both edges
    # of every action that takes a number are in the test below.
    error = refusal_of(clamp_file({"id": "elm.wide", **clamp}))

    assert (error.path, error.problem) == ("clamps[0]", problem)


@pytest.mark.parametrize(
    ("kind", "service", "data_key", "scale"),
    [
        (ClampKind.SET_BRIGHTNESS, HouseService.LIGHT_TURN_ON, "brightness_pct", 1),
        (ClampKind.SET_TEMPERATURE, HouseService.CLIMATE_SET_TEMPERATURE, "temperature", 1),
        (ClampKind.SET_VOLUME, HouseService.MEDIA_VOLUME_SET, "volume_level", 100),
        (ClampKind.SET_POSITION, HouseService.COVER_SET_POSITION, "position", 1),
        (ClampKind.SET_COLOR_TEMP, HouseService.LIGHT_TURN_ON, "color_temp_kelvin", 1),
    ],
    ids=["brightness", "temperature", "volume", "position", "white"],
)
def test_the_widest_clamp_is_exactly_the_range_of_the_frozen_service_data(
    kind: ClampKind, service: HouseService, data_key: str, scale: int
) -> None:
    # A volume is a percentage for a person and a fraction for Home Assistant, hence the scale.
    field = SERVICE_DATA[service][data_key]
    low, high = field.low * scale, field.high * scale

    def clamp(minimum: float, maximum: float) -> dict[str, object]:
        return clamp_file({"id": "elm.edge", "action": kind.value, "min": minimum, "max": maximum})

    widest = parse_policy(clamp(low, high)).clamps[0]
    assert (widest.kind, widest.minimum, widest.maximum) == (kind, low, high)
    assert refusal_of(clamp(low - 0.5, high)).path == "clamps[0]"
    assert refusal_of(clamp(low, high + 0.5)).path == "clamps[0]"


# ------------------------------------------------------------------------------------------------
# `policy.loaded`: the one log line of this package, and what it may and may not carry.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("file", "counts"),
    [
        pytest.param(None, {"never_rules": 1, "clamps": 3, "routines": 3}, id="the example file"),
        # The counts are the document's own ADDITIONS, not the built-in NEVER list.
        pytest.param({"serial": 1}, {"never_rules": 0, "clamps": 0, "routines": 0}, id="empty"),
    ],
)
def test_a_parsed_document_is_returned_and_reported_once_with_counts_only(
    file: dict[str, object] | None, counts: dict[str, int]
) -> None:
    telemetry = RecordingTelemetry()
    raw = elm_policy_file() if file is None else file

    document = PolicyDocumentParser(telemetry).parse(raw)

    assert document == parse_policy(raw)
    (loaded,) = telemetry.events
    assert (loaded.event, loaded.level) == (LogEvent.POLICY_LOADED, LogLevel.INFO)
    assert loaded.fields == {"serial": document.serial, **counts}
    assert (telemetry.spans, telemetry.metrics) == ([], [])


def test_a_refused_document_is_raised_to_the_caller_and_nothing_is_logged_here() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(PolicyDocumentError, match=r"^challenge_ttl_s: "):
        PolicyDocumentParser(telemetry).parse({"serial": 1, "challenge_ttl_s": 600})

    assert telemetry.events == []


# ------------------------------------------------------------------------------------------------
# `colors`: a key alone gives a light a colour only where the owner said so.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("file", "opened"),
    [
        pytest.param({"serial": 1}, False, id="a file that says nothing says no"),
        pytest.param({"serial": 1, "colors": {}}, False, id="an empty section says no too"),
        pytest.param({"serial": 1, "colors": {"key_alone": False}}, False, id="no"),
        pytest.param({"serial": 1, "colors": {"key_alone": True}}, True, id="yes"),
    ],
)
def test_colours_are_opened_to_a_key_only_by_saying_so(
    file: dict[str, object], opened: bool
) -> None:
    assert parse_policy(file).colors_key_alone is opened


@pytest.mark.parametrize("value", ["yes", 1, None, [True]], ids=["text", "one", "null", "list"])
def test_the_word_for_colours_is_true_or_false_and_nothing_like_it(value: object) -> None:
    error = refusal_of(broken(("colors", "key_alone"), value))

    assert (error.path, error.problem) == ("colors.key_alone", "must be true or false")


def test_a_white_may_be_clamped_for_one_light_by_its_reference() -> None:
    lamp = {"domain": "light", "platform": "hue", "unique_id": "elm-lounge-lamp"}
    white = {"id": "elm.lamp", "action": "set_color_temp", "min": 2000, "max": 3000, "entity": lamp}

    (clamp,) = parse_policy(clamp_file(white)).clamps

    assert clamp == NumericClamp(
        "elm.lamp", ClampKind.SET_COLOR_TEMP, 2000.0, 3000.0, entity=EntityRef(**lamp)
    )
    pinned_wrong = {**white, "entity": {**lamp, "domain": "media_player"}}
    assert refusal_of(clamp_file(pinned_wrong)).path == "clamps[0].entity.domain"
