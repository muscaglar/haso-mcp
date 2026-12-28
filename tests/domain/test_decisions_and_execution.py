from __future__ import annotations

from dataclasses import fields

import pytest

from haso_house.domain import (
    ActuationRef,
    CallContext,
    Client,
    EntityAction,
    EntityVerdict,
    KeyCheck,
    PolicyExplanation,
    ProposedAction,
    RoutineRun,
    TurnClaims,
)

_POLICY_INPUT = (ProposedAction, EntityAction, RoutineRun)
_EXECUTION_NAMES = tuple(spec.name for spec in fields(ActuationRef))


@pytest.mark.parametrize(
    ("classes", "forbidden"),
    [
        # A voice can be imitated and a phone can say it is a speaker, so neither who spoke nor
        # where a turn began reaches a decision: what tells callers apart is their key.
        (
            (*_POLICY_INPUT, TurnClaims, CallContext),
            ("speaker", "identity", "voice", "device", "phone", "origin"),
        ),
        # The key and the digest travel in an ActuationRef, so `policy_explain` and the reach
        # generator can ask the engine the same question without inventing a key.
        (_POLICY_INPUT, _EXECUTION_NAMES),
        # What is logged and audited about a caller holds nothing a key could be rebuilt from.
        ((Client, KeyCheck), ("key_hash", "sha", "secret", "token")),
        # An explanation describes a decision; it holds no approval and nothing executable.
        ((PolicyExplanation, EntityVerdict), ("action", "approval", "seal")),
    ],
    ids=[
        "no speaker and no place",
        "nothing about execution",
        "no key material",
        "nothing executable",
    ],
)
def test_a_value_has_no_field_for_what_it_must_never_carry(
    classes: tuple[type, ...], forbidden: tuple[str, ...]
) -> None:
    names = {spec.name for cls in classes for spec in fields(cls)}

    assert not {name for name in names if any(word in name for word in forbidden)}
