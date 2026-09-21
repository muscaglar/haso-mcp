"""ONE classification: which of the five reasons a 401 or a 403 stands for."""

from __future__ import annotations

import pytest

from haso_house.domain.client_keys import KeyCheck, KeyStatus
from haso_house.ports.telemetry_labels import AuthFailure
from haso_house.testing.builders import operator_client, voice_client
from haso_house.testing.elm_cottage import kitchen_node
from haso_mcp.auth_journal import classify

UNKNOWN = KeyCheck(KeyStatus.UNKNOWN)
EXPIRED = KeyCheck(KeyStatus.EXPIRED, voice_client("retired-node", area="study"))
VALID = KeyCheck(KeyStatus.VALID, kitchen_node())
VALID_OPERATOR = KeyCheck(KeyStatus.VALID, operator_client("laptop"))
SUSPENDED = KeyCheck(KeyStatus.VALID, voice_client("lounge-node", area="lounge", suspended=True))
EXPIRED_AND_SUSPENDED = KeyCheck(
    KeyStatus.EXPIRED, voice_client("lounge-node", area="lounge", suspended=True)
)


@pytest.mark.parametrize("status", [200, 307, 400, 429, 500])
def test_only_a_401_or_a_403_is_an_authentication_failure(status: int) -> None:
    assert classify(status, True, EXPIRED) is None, "whatever the key: this is no refusal of it"


@pytest.mark.parametrize("status", [401, 403])
def test_no_bearer_key_is_missing(status: int) -> None:
    assert classify(status, False, None) is AuthFailure.MISSING


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_no_client_has_is_unknown_key(status: int) -> None:
    assert classify(status, True, UNKNOWN) is AuthFailure.UNKNOWN_KEY


def test_a_presented_key_nothing_vouches_for_is_unknown_key() -> None:
    assert classify(401, True, None) is AuthFailure.UNKNOWN_KEY


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("check", [EXPIRED, EXPIRED_AND_SUSPENDED])
def test_a_key_past_its_lifetime_is_expired_key_whatever_else_is_true(
    status: int, check: KeyCheck
) -> None:
    assert classify(status, True, check) is AuthFailure.EXPIRED_KEY


def test_a_valid_key_of_a_suspended_client_with_a_403_is_suspended() -> None:
    assert classify(403, True, SUSPENDED) is AuthFailure.SUSPENDED


@pytest.mark.parametrize("check", [VALID, VALID_OPERATOR])
def test_any_other_403_is_wrong_mount(check: KeyCheck) -> None:
    assert classify(403, True, check) is AuthFailure.WRONG_MOUNT


@pytest.mark.parametrize("check", [VALID, SUSPENDED])
def test_a_401_for_a_key_the_gate_found_valid_is_what_the_verifier_saw_an_unknown_key(
    check: KeyCheck,
) -> None:
    assert classify(401, True, check) is AuthFailure.UNKNOWN_KEY
