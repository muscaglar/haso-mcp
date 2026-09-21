"""The engine fits both of its ports, and nothing it is handed could carry a speaker identity."""

from __future__ import annotations

import dataclasses
import inspect
import typing

from haso_house.domain.approved import ActuationRef
from haso_house.domain.clients import Client
from haso_house.domain.decisions import EntityAction, ProposedAction, RoutineRun
from haso_house.domain.evidence import Evidence, SoftConfirmation
from haso_house.domain.policy_rules import PolicyDocument
from haso_house.domain.turn import TurnClaims
from haso_house.policy.engine import PolicyEngine
from haso_house.ports.actuation_path import PolicyDecider, PolicyExplainer
from tests.policy_engine.bench import Bench

INPUT_TYPES = (
    ProposedAction,
    EntityAction,
    RoutineRun,
    TurnClaims,
    Client,
    ActuationRef,
    Evidence,
    SoftConfirmation,
)
"""Every dataclass a caller builds to ask the engine something."""

IDENTITY_WORDS = ("speaker", "identity", "voiceprint", "person", "user", "who", "resident")


def test_the_engine_is_assignable_to_both_ports() -> None:
    engine = Bench.build().engine

    decider: PolicyDecider = engine
    explainer: PolicyExplainer = engine

    assert (decider.serial, explainer) == (7, engine)


def test_the_serial_is_the_policy_documents() -> None:
    assert Bench.build(PolicyDocument(serial=41)).engine.serial == 41


def test_the_public_api_has_exactly_the_specified_parameters() -> None:
    def parameters(function: object) -> list[str]:
        assert callable(function)
        return list(inspect.signature(function).parameters)

    assert parameters(PolicyEngine) == [
        "document",
        "never",
        "audited",
        "minter",
        "clock",
        "telemetry",
    ]
    assert parameters(PolicyEngine.evaluate) == ["self", "proposal", "ref", "snapshot", "proof"]
    assert parameters(PolicyEngine.readable) == ["self", "client", "entities"]
    assert parameters(PolicyEngine.explain) == ["self", "proposal", "snapshot"]
    assert inspect.signature(PolicyEngine.evaluate).parameters["proof"].default is None


def test_speaker_identity_cannot_reach_evaluate() -> None:
    # Identity is a personalisation hint. It decides nothing, because it cannot even arrive.
    names = {
        f"{input_type.__name__}.{field.name}"
        for input_type in INPUT_TYPES
        for field in dataclasses.fields(input_type)
    }

    suspicious = sorted(
        name for name in names if any(word in name.split(".")[1].lower() for word in IDENTITY_WORDS)
    )

    assert not suspicious, f"a field that could carry who is speaking: {suspicious}"


def members(annotation: object) -> set[object]:
    """The plain types an annotation allows, with unions and `type` aliases opened up."""
    opened = getattr(annotation, "__value__", annotation)
    arguments = typing.get_args(opened)
    if not arguments:
        return {opened}
    return {member for argument in arguments for member in members(argument)}


def test_the_input_types_checked_above_are_the_ones_evaluate_takes() -> None:
    hints = typing.get_type_hints(PolicyEngine.evaluate)
    proposal_fields = typing.get_type_hints(ProposedAction)

    assert hints["proposal"] is ProposedAction
    assert hints["ref"] is ActuationRef
    assert members(hints["proof"]) == {SoftConfirmation, Evidence, type(None)}
    assert proposal_fields["client"] is Client
    assert proposal_fields["claims"] is TurnClaims
    assert members(proposal_fields["work"]) == {EntityAction, RoutineRun}
