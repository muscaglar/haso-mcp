from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    CLAMPED_KEY_ALONE_SERVICES,
    KEY_ALONE_SERVICES,
    KIND_SCOPES,
    REFUSED_WITNESS_PLATFORMS,
    AnnounceSource,
    AreaId,
    AuditedTargets,
    ClampKind,
    Client,
    ClientConfirm,
    ClientId,
    ClientKind,
    Entity,
    EntityLimits,
    EntityRef,
    HouseService,
    InvalidValueError,
    KeyAloneScope,
    LabelId,
    NumericClamp,
    OutboxPriority,
    PolicyDocument,
    Routine,
    RoutineId,
    Scope,
    WitnessScope,
    covers,
)
from haso_house.testing import (
    GOODNIGHT_SCRIPT,
    HOUSE_NOTICE,
    KITCHEN_BUTTON,
    KITCHEN_COOKING_SCENE,
    elm_policy,
    kitchen_node,
    make_entity,
    operator_client,
    voice_client,
)


def test_the_reviewed_tier_lists_are_the_reversible_services_and_the_two_clamped_ones() -> None:
    witness_only = {
        HouseService.SCRIPT_TURN_ON,
        HouseService.CLIMATE_SET_HVAC_MODE,
        HouseService.COVER_OPEN,
        HouseService.COVER_CLOSE,
        HouseService.COVER_STOP,
        HouseService.COVER_SET_POSITION,
        HouseService.VACUUM_START,
        HouseService.VACUUM_RETURN_TO_BASE,
    }

    assert set(HouseService) - KEY_ALONE_SERVICES == witness_only
    # With no clamp configured these two need a witness: an empty policy.yaml must not let a
    # stolen key turn the heating to its maximum.
    assert {
        HouseService.MEDIA_VOLUME_SET,
        HouseService.CLIMATE_SET_TEMPERATURE,
    } == CLAMPED_KEY_ALONE_SERVICES
    assert CLAMPED_KEY_ALONE_SERVICES <= KEY_ALONE_SERVICES


def test_only_declared_routines_and_audited_scenes_can_be_turned_on() -> None:
    audited = AuditedTargets.of(elm_policy())
    goodnight = make_entity("script.goodnight", platform="script", unique_id="elm-goodnight")
    cooking = make_entity(
        "scene.kitchen_cooking", platform="homeassistant", unique_id="elm-kitchen-cooking"
    )

    assert goodnight.ref == GOODNIGHT_SCRIPT
    assert cooking.ref == KITCHEN_COOKING_SCENE
    assert audited.permits(HouseService.SCRIPT_TURN_ON, goodnight)
    assert audited.permits(HouseService.SCENE_TURN_ON, cooking)
    assert not audited.permits(HouseService.SCRIPT_TURN_ON, make_entity("script.unlock_all"))
    assert not audited.permits(HouseService.SCENE_TURN_ON, make_entity("scene.leave_open"))
    assert audited.permits(HouseService.LIGHT_TURN_ON, make_entity("light.kitchen_ceiling"))


def test_an_empty_policy_audits_nothing() -> None:
    audited = AuditedTargets.of(PolicyDocument(serial=1))

    assert not audited.scripts
    assert not audited.scenes


@pytest.mark.parametrize(
    ("minimum", "maximum", "stated", "ok"),
    [
        (21.0, 16.0, None, False),
        (16.0, 21.0, 20.0, False),
        (22.0, 21.0, 23.0, False),
        (16.0, 21.0, 23.0, True),
        (0.0, 40.0, None, True),  # no stated maximum: the person saying the number changes nothing
        (20.0, 20.0, 20.0, True),
    ],
)
def test_a_clamp_needs_minimum_then_maximum_then_stated_maximum(
    minimum: float, maximum: float, stated: float | None, ok: bool
) -> None:
    if ok:
        NumericClamp("test.clamp", ClampKind.SET_TEMPERATURE, minimum, maximum, stated)
    else:
        with pytest.raises(InvalidValueError):
            NumericClamp("test.clamp", ClampKind.SET_TEMPERATURE, minimum, maximum, stated)


@pytest.mark.parametrize("ttl", [0.0, 60.5])
def test_nobody_can_configure_a_challenge_to_outlive_sixty_seconds(ttl: float) -> None:
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, challenge_ttl_s=ttl)


@pytest.mark.parametrize(
    "about",
    [
        "",
        "x" * 101,
        "lights\nout",
        "lights\u2029out",  # a paragraph separator
        "lights\tout",
        "\u202elights out",  # a direction mark, a format character as the next four are
        "lights\u200dout",  # a zero-width joiner
        "lights\u200bout",  # a zero-width space
        "lights\u00adout",  # a soft hyphen
        "lights out\U000e0041",  # a tag character, which a model reads and a person never sees
        "lights\ue000out",  # a private-use code point
        "lights\ud800out",  # a surrogate
        "lights\uffffout",  # a code point Unicode never assigns
    ],
)
@pytest.mark.parametrize("field", ["about", "ask"])
def test_what_a_routine_is_about_and_asks_is_one_printable_line_of_at_most_a_hundred_characters(
    about: str, field: str
) -> None:
    # The description of `run_routine` shows `about` to a model: a second line could pose as
    # another instruction there, an invisible character could hide one, and a long one could crowd
    # out the tool. `ask` is said to a person before every run, under the very same rule. A letter,
    # mark, number, punctuation mark, symbol or space of any script is fine.
    def routine(line: str) -> Routine:
        if field == "about":
            return Routine(RoutineId("goodnight"), GOODNIGHT_SCRIPT, "Good night.", about=line)
        return Routine(RoutineId("goodnight"), GOODNIGHT_SCRIPT, "Good night.", ask=line)

    assert getattr(routine("x" * 100), field) == "x" * 100
    routine("お休み\u3000なさい\uff1f")
    routine("Cafe\u0301, 5 €")
    with pytest.raises(InvalidValueError, match=f"routine 'goodnight': {field} must be one"):
        routine(about)


@pytest.mark.parametrize(
    "ask",
    ["   ", "\u3000", "\u00a0", "?", "... ?!"],
    ids=["spaces", "an ideographic space", "a no-break space", "a question mark", "punctuation"],
)
def test_what_a_routine_asks_holds_a_letter_or_a_digit(ask: str) -> None:
    # A client puts the question to a person: of spaces or punctuation alone it has nothing to
    # say, so the routine would ask what nobody can answer, and never run.
    def asking(line: str) -> Routine:
        return Routine(RoutineId("restart"), GOODNIGHT_SCRIPT, "Restarting.", ask=line)

    said = ("5?", "Ja?", "\u672c\u5f53\u306b\uff1f")
    assert tuple(asking(line).ask for line in said) == said
    with pytest.raises(InvalidValueError, match=r"ask must .* with a letter or a digit"):
        asking(ask)


def test_a_policy_document_holds_at_most_forty_two_routines() -> None:
    routines = tuple(
        Routine(RoutineId(f"routine_{number}"), GOODNIGHT_SCRIPT, "Done.") for number in range(43)
    )

    assert len(PolicyDocument(serial=1, routines=routines[:42]).routines) == 42
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, routines=routines)


@pytest.mark.parametrize(("alone", "witnessed"), [(1, 1), (16, 16), (32, 64)])
def test_caps_inside_the_hard_bounds_are_accepted(alone: int, witnessed: int) -> None:
    limits = EntityLimits(alone, witnessed)

    assert (limits.key_alone_max_entities, limits.witness_max_entities) == (alone, witnessed)


@pytest.mark.parametrize(
    ("alone", "witnessed"),
    [(0, 12), (33, 64), (6, 65), (7, 6)],
    ids=["none", "key alone over 32", "witness over 64", "witness below the key"],
)
def test_no_cap_leaves_the_hard_bounds_and_a_witness_never_allows_less_than_the_key(
    alone: int, witnessed: int
) -> None:
    with pytest.raises(InvalidValueError):
        EntityLimits(alone, witnessed)


@pytest.mark.parametrize(("own", "effective"), [(None, 6), (4, 4), (6, 6), (7, 6)])
def test_a_clients_own_cap_can_lower_the_key_alone_cap_and_never_raise_it(
    own: int | None, effective: int
) -> None:
    met = EntityLimits().lowered_to(own)

    assert (met.key_alone_max_entities, met.witness_max_entities) == (effective, 12)


@pytest.mark.parametrize(("witnessed", "on_a_yes"), [(12, 12), (32, 32), (64, 32)])
def test_a_yes_never_opens_more_than_a_key_alone_approval_can_hold(
    witnessed: int, on_a_yes: int
) -> None:
    assert EntityLimits(6, witnessed).most_on_a_yes == on_a_yes


@pytest.mark.parametrize("own", [0, 33])
def test_a_clients_own_cap_is_one_to_thirty_two(own: int) -> None:
    with pytest.raises(InvalidValueError):
        KeyAloneScope(max_entities=own)
    assert KeyAloneScope(max_entities=32).max_entities == 32
    assert KeyAloneScope().max_entities is None


def test_a_policy_document_finds_its_routines() -> None:
    policy = elm_policy()

    goodnight = policy.routine(RoutineId("goodnight"))
    assert goodnight is not None
    assert goodnight.key_alone
    welcome = policy.routine(RoutineId("welcome_home"))
    assert welcome is not None
    assert not welcome.key_alone, "a routine is WITNESS tier unless the policy says otherwise"
    assert policy.routine(RoutineId("self_destruct")) is None
    assert policy.soft_confirm.when_no_wake_word
    assert policy.soft_confirm.when_media_playing


def test_a_suspended_client_has_no_scopes() -> None:
    assert voice_client().has_scope(Scope.HOUSE_ACT)
    assert not voice_client().has_scope(Scope.OPERATOR_READ)
    assert not voice_client(suspended=True).has_scope(Scope.HOUSE_ACT)


def test_a_client_holds_only_the_scopes_of_its_kind() -> None:
    assert KIND_SCOPES[ClientKind.OPERATOR] == {Scope.OPERATOR_READ, Scope.OPERATOR_TRANSCRIPTS}
    with pytest.raises(InvalidValueError):
        Client(ClientId("laptop"), ClientKind.OPERATOR, frozenset({Scope.HOUSE_ACT}))


def test_the_kinds_are_voice_and_operator_and_what_people_said_is_for_an_operator_alone() -> None:
    assert {kind.value for kind in ClientKind} == {"voice", "operator"}
    assert Scope.OPERATOR_TRANSCRIPTS not in KIND_SCOPES[ClientKind.VOICE]
    with pytest.raises(InvalidValueError, match=r"cannot hold .*operator:transcripts"):
        Client(ClientId("kitchen-node"), ClientKind.VOICE, frozenset({Scope.OPERATOR_TRANSCRIPTS}))


_NOTICE = AnnounceSource(HOUSE_NOTICE)


def test_a_listed_helper_is_tainted_and_normal_unless_the_owner_says_otherwise() -> None:
    assert (_NOTICE.priority, _NOTICE.tainted) == (OutboxPriority.NORMAL, True)


@pytest.mark.parametrize(
    ("sources", "told"),
    [
        ([AnnounceSource(EntityRef("sensor", "demo", "elm-notice"))], "an input_text helper"),
        ([_NOTICE, _NOTICE], "one helper twice"),
        (
            [AnnounceSource(EntityRef("input_text", "input_text", f"n{n}")) for n in range(5)],
            "at most 4",
        ),
    ],
)
def test_announce_from_takes_up_to_four_different_text_helpers(
    sources: list[AnnounceSource], told: str
) -> None:
    with pytest.raises(InvalidValueError, match=told):
        voice_client(announce_from=sources)


def test_only_a_voice_client_speaks_so_only_a_voice_client_lists_a_helper() -> None:
    with pytest.raises(InvalidValueError, match="only a voice client"):
        replace(operator_client(), announce_from=(_NOTICE,))


def test_a_client_without_the_two_narrowing_keys_runs_every_routine_and_is_asked_nothing_more() -> (
    None
):
    node = voice_client()

    assert (node.confirm, node.routines) == (None, None)
    assert node.may_run(RoutineId("goodnight"))
    assert not node.asks_first(routine=True)
    assert not node.asks_first(routine=False)


def test_routines_are_the_only_ones_there_are_for_the_client() -> None:
    one = voice_client(routines=[RoutineId("goodnight")])
    none = voice_client(routines=[])

    assert one.may_run(RoutineId("goodnight"))
    assert not one.may_run(RoutineId("welcome_home"))
    assert not none.may_run(RoutineId("goodnight")), "an empty set is none, never every one"


def test_confirm_has_every_routine_asked_about_or_every_request() -> None:
    before_routines = voice_client(confirm=ClientConfirm.ROUTINES)
    always = voice_client(confirm=ClientConfirm.ALWAYS)

    assert before_routines.asks_first(routine=True)
    assert not before_routines.asks_first(routine=False)
    assert always.asks_first(routine=True)
    assert always.asks_first(routine=False)


@pytest.mark.parametrize(
    "narrowed",
    [{"confirm": ClientConfirm.ALWAYS}, {"routines": frozenset[RoutineId]()}],
    ids=["confirm", "routines"],
)
def test_only_a_voice_client_acts_so_only_a_voice_client_takes_the_narrowing_keys(
    narrowed: dict[str, Any],
) -> None:
    with pytest.raises(InvalidValueError, match="only a voice client"):
        replace(operator_client(), **narrowed)


def test_the_transcripts_scope_only_adds_to_operator_read() -> None:
    both = frozenset({Scope.OPERATOR_READ, Scope.OPERATOR_TRANSCRIPTS})

    assert operator_client(transcripts=True).scopes == both
    with pytest.raises(InvalidValueError, match=r"adds to operator:read .* list both"):
        Client(ClientId("laptop"), ClientKind.OPERATOR, frozenset({Scope.OPERATOR_TRANSCRIPTS}))


def test_a_witness_pin_is_a_binary_sensor_a_person_must_touch() -> None:
    assert kitchen_node().witness_pin == KITCHEN_BUTTON
    # A light in the client's own room would let a stolen key press its own witness.
    with pytest.raises(InvalidValueError):
        voice_client(witness_pin=EntityRef("light", "hue", "elm-kitchen-ceiling"))


# Written out: a name dropped from the constant must turn the test below red.
_SOFTWARE_DRIVEN = ("mqtt", "tasmota", "template", "group", "threshold", "trend", "bayesian")
_CLOCK_OR_POLLED = ("tod", "workday", "command_line", "rest", "ping")


def _accepted_as_witness(platform: str) -> bool:
    try:
        voice_client(witness_pin=EntityRef("binary_sensor", platform, "elm-kitchen-confirm"))
    except InvalidValueError:
        return False
    return True


def test_a_witness_pin_cannot_be_something_software_can_switch() -> None:
    written = _SOFTWARE_DRIVEN + _CLOCK_OR_POLLED

    # One comparison of the whole list, so a failure names every platform that got through.
    assert set(written) <= REFUSED_WITNESS_PLATFORMS
    assert [platform for platform in written if _accepted_as_witness(platform)] == []
    assert _accepted_as_witness(KITCHEN_BUTTON.platform)


# ------------------------------------------------------------------------------------------------
# `covers`: THE rule for what a scope reaches. The engine, `reach` and the reads all ask it.
# ------------------------------------------------------------------------------------------------

HOUSE = frozenset({AreaId("kitchen"), AreaId("lounge")})
LIGHTS = frozenset({"light"})
KITCHEN_ONLY = frozenset({AreaId("kitchen")})
WITNESSED = frozenset({LabelId("haso_witness")})
KITCHEN_LIGHT = make_entity("light.kitchen_ceiling", area="kitchen")
LOUNGE_TV = make_entity("media_player.lounge_tv", area="lounge")
SPARE_LIGHT = make_entity("light.loft_spare")
ATTIC_LIGHT = make_entity("light.attic_ceiling", area="attic")
LABELLED_HATCH = make_entity("cover.meter_hatch", labels=["haso_witness"])

COVERING: dict[str, tuple[KeyAloneScope | WitnessScope, Entity, bool]] = {
    "an empty scope": (KeyAloneScope(), KITCHEN_LIGHT, False),
    "a listed area": (KeyAloneScope(KITCHEN_ONLY), KITCHEN_LIGHT, True),
    "an area that is not listed": (KeyAloneScope(KITCHEN_ONLY), LOUNGE_TV, False),
    "all: any area of the house": (KeyAloneScope(all_areas=True), LOUNGE_TV, True),
    "all: an entity with no area": (KeyAloneScope(all_areas=True), SPARE_LIGHT, False),
    "all: an area the house lacks": (KeyAloneScope(all_areas=True), ATTIC_LIGHT, False),
    "all, of its domains": (KeyAloneScope(all_areas=True, domains=LIGHTS), KITCHEN_LIGHT, True),
    "all, of another domain": (KeyAloneScope(all_areas=True, domains=LIGHTS), LOUNGE_TV, False),
    "a listed area, of another domain": (
        KeyAloneScope(frozenset({AreaId("lounge")}), domains=LIGHTS),
        LOUNGE_TV,
        False,
    ),
    "a shared pin ignores the domains": (
        KeyAloneScope(shared=frozenset({LOUNGE_TV.ref}), domains=LIGHTS),
        LOUNGE_TV,
        True,
    ),
    "a label ignores the domains, and needs no area": (
        WitnessScope(labels=WITNESSED, domains=LIGHTS),
        LABELLED_HATCH,
        True,
    ),
    "witness: all, of another domain": (
        WitnessScope(all_areas=True, domains=LIGHTS),
        LOUNGE_TV,
        False,
    ),
    "witness: all never reaches the area-less": (
        WitnessScope(all_areas=True),
        SPARE_LIGHT,
        False,
    ),
}


@pytest.mark.parametrize("case", COVERING)
def test_what_a_scope_covers(case: str) -> None:
    scope, entity, expected = COVERING[case]

    assert covers(scope, entity, HOUSE) is expected


_ENTITIES = (KITCHEN_LIGHT, LOUNGE_TV, SPARE_LIGHT, ATTIC_LIGHT, LABELLED_HATCH)
_AREAS = st.frozensets(st.sampled_from([AreaId("kitchen"), AreaId("lounge"), AreaId("attic")]))
_DOMAINS = st.frozensets(st.sampled_from(["light", "media_player", "cover"]))
_SCOPES = st.one_of(
    st.builds(
        KeyAloneScope,
        areas=_AREAS,
        shared=st.frozensets(st.sampled_from([entity.ref for entity in _ENTITIES])),
        all_areas=st.booleans(),
        domains=_DOMAINS,
    ),
    st.builds(
        WitnessScope,
        areas=_AREAS,
        labels=st.sampled_from([frozenset[LabelId](), WITNESSED]),
        all_areas=st.booleans(),
        domains=_DOMAINS,
    ),
)


@settings(derandomize=True, database=None, deadline=None, max_examples=400)
@given(scope=_SCOPES)
def test_domains_only_ever_narrow_what_the_same_areas_reach(
    scope: KeyAloneScope | WitnessScope,
) -> None:
    unfiltered = replace(scope, domains=None)

    narrowed = {e.entity_id for e in _ENTITIES if covers(scope, e, HOUSE)}

    assert narrowed <= {e.entity_id for e in _ENTITIES if covers(unfiltered, e, HOUSE)}
