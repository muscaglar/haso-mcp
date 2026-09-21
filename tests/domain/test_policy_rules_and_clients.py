from __future__ import annotations

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.clients import (
    KIND_SCOPES,
    REFUSED_WITNESS_PLATFORMS,
    Client,
    ClientKind,
)
from haso_house.domain.entities import EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, RoutineId
from haso_house.domain.policy_rules import (
    CLAMPED_KEY_ALONE_SERVICES,
    KEY_ALONE_SERVICES,
    WITNESS_LABEL,
    AuditedTargets,
    NumericClamp,
    PolicyDocument,
)
from haso_house.domain.scopes import Scope
from haso_house.domain.services import HouseService
from haso_house.testing.builders import make_entity, voice_client
from haso_house.testing.elm_cottage import (
    GOODNIGHT_SCRIPT,
    KITCHEN_BUTTON,
    KITCHEN_COOKING_SCENE,
    elm_policy,
    kitchen_node,
)


def test_the_key_alone_services_are_the_reversible_ones_only() -> None:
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
    assert WITNESS_LABEL == "haso_witness"


def test_volume_and_set_point_are_key_alone_only_inside_a_clamp() -> None:
    # With no clamp configured these need a witness: an empty policy.yaml must not let a stolen
    # key turn the heating to its maximum.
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
    ("minimum", "maximum", "stated"), [(21.0, 16.0, None), (16.0, 21.0, 20.0), (22.0, 21.0, 23.0)]
)
def test_a_clamp_needs_minimum_then_maximum_then_stated_maximum(
    minimum: float, maximum: float, stated: float | None
) -> None:
    with pytest.raises(InvalidValueError):
        NumericClamp("test.clamp", ActionKind.SET_TEMPERATURE, minimum, maximum, stated)


def test_a_clamp_without_a_stated_maximum_is_valid() -> None:
    assert NumericClamp("test.clamp", ActionKind.SET_VOLUME, 0.0, 40.0).stated_maximum is None


@pytest.mark.parametrize("ttl", [0.0, -1.0, 60.5])
def test_nobody_can_configure_a_challenge_to_outlive_sixty_seconds(ttl: float) -> None:
    with pytest.raises(InvalidValueError):
        PolicyDocument(serial=1, challenge_ttl_s=ttl)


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


def test_a_client_carries_no_key_material() -> None:
    names = set(type(voice_client()).__dataclass_fields__)

    assert not {name for name in names if "key_hash" in name or "sha" in name or "secret" in name}


def test_a_client_holds_only_the_scopes_of_its_kind() -> None:
    assert KIND_SCOPES[ClientKind.OPERATOR] == {Scope.OPERATOR_READ}
    with pytest.raises(InvalidValueError):
        Client(ClientId("laptop"), ClientKind.OPERATOR, frozenset({Scope.HOUSE_ACT}))
    with pytest.raises(InvalidValueError):
        Client(ClientId("hooks"), ClientKind.AUTOMATION, frozenset({Scope.OPERATOR_READ}))


def test_a_witness_pin_is_a_binary_sensor_a_person_must_touch() -> None:
    assert kitchen_node().witness_pin == KITCHEN_BUTTON
    # A light in the client's own room would let a stolen key press its own witness.
    with pytest.raises(InvalidValueError):
        voice_client(witness_pin=EntityRef("light", "hue", "elm-kitchen-ceiling"))


@pytest.mark.parametrize("platform", sorted(REFUSED_WITNESS_PLATFORMS))
def test_a_witness_pin_cannot_be_something_software_can_switch(platform: str) -> None:
    assert "mqtt" in REFUSED_WITNESS_PLATFORMS
    with pytest.raises(InvalidValueError):
        voice_client(witness_pin=EntityRef("binary_sensor", platform, "elm-kitchen-confirm"))
