"""Policy decisions: what the engine is asked, and the three things it can answer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from haso_house.domain.actions import ActionKind
from haso_house.domain.approved import ApprovedAction
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import ClientId, DecisionId, EntityId, PolicyHash, RoutineId
from haso_house.domain.policy_rules import NumericClamp
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TurnClaims


@dataclass(frozen=True, slots=True)
class EntityAction:
    """What `act` and the fast path propose: one kind of action on RESOLVED entities.

    Attributes:
        kind: What to do.
        entities: The resolved targets, every one of them.
        value: Requested number or word, before clamping.
        unit: Unit of `value`, when given.
        named_ids: The entity ids the caller wrote out itself (empty for a description such as
            "the hallway lights", and always for the fast path). ONLY these may ever be named back
            to the caller in a refusal, so that a refusal cannot list what it did not know.
    """

    kind: ActionKind
    entities: tuple[Entity, ...]
    value: float | str | None = None
    unit: str | None = None
    named_ids: frozenset[EntityId] = frozenset()


@dataclass(frozen=True, slots=True)
class RoutineRun:
    """What `run_routine` proposes: one routine, whose script the engine looks up itself."""

    routine: RoutineId


type ProposedWork = EntityAction | RoutineRun
"""The two things a client can ask the house to do. Exhaustive: match on the classes."""


@dataclass(frozen=True, slots=True)
class ProposedAction:
    """A request with its targets resolved, put to the policy engine: everything it may look at.

    The story of an actuation is told by three types: an `ActRequest` (what the client asked for)
    is resolved into a `ProposedAction` (what that would touch), which the engine may turn into an
    `ApprovedAction` (what will run). Nothing here concerns execution: the idempotency key and
    the argument digest travel separately, in an `ActuationRef`, so that `policy_explain` and the
    reach generator can ask the same question without inventing one. There is deliberately no
    speaker identity either: it is a personalisation hint, and a test asserts this type has no
    field that could carry one.

    Attributes:
        decision_id: Minted by the caller; ties decision, execution and audit together.
        client: The authenticated caller, with its scopes and area.
        tool: The entry point being served.
        claims: The client's turn claims. They can only raise the tier.
        session_tainted: The SERVER's own view of the session (the taint mirror). True refuses
            `act` and `run_routine`, and `handle_utterance` when the turn had no wake word.
        work: What is proposed.
    """

    decision_id: DecisionId
    client: Client
    tool: EntryPoint
    claims: TurnClaims
    session_tainted: bool
    work: ProposedWork


@dataclass(frozen=True, slots=True)
class ValueAdjustment:
    """A clamp changed the requested value. Reported to the client in `detail.clamped`."""

    clamp_id: str
    requested: float
    applied: float


@dataclass(frozen=True, slots=True)
class Approved:
    """Go ahead. `action` is ready for the executor."""

    action: ApprovedAction
    adjustment: ValueAdjustment | None = None


@dataclass(frozen=True, slots=True)
class NeedsConfirmation:
    """Allowed, but only once confirmed. The caller mints a challenge bound to these values.

    Attributes:
        decision_id: The evaluation that produced it.
        kind: SOFT for a KEY_ALONE action that still wants a yes; WITNESS for the WITNESS tier.
        tier: The tier the request was placed in.
        entity_ids: The resolved targets, sorted.
        policy_hash: Compare with the hash of the re-evaluation at confirm time.
        prompt: Server-authored sentence describing what will happen once confirmed.
    """

    decision_id: DecisionId
    kind: ConfirmationKind
    tier: Tier
    entity_ids: tuple[EntityId, ...]
    policy_hash: PolicyHash
    prompt: str


@dataclass(frozen=True, slots=True)
class Refused:
    """No. `reason` says why; nothing will make the same request succeed.

    Attributes:
        decision_id: The evaluation that produced it.
        reason: A refusal reason code.
        tier: The tier the request was placed in, when it got that far.
        blocked: NEVER targets the caller had NAMED ITSELF (`EntityAction.named_ids`). Empty
            for every other reason, and for a NEVER target reached through a description: naming
            it would tell the caller about an entity it did not know.
    """

    decision_id: DecisionId
    reason: ReasonCode
    tier: Tier | None = None
    blocked: tuple[EntityId, ...] = ()


type Decision = Approved | NeedsConfirmation | Refused
"""The answer of `PolicyDecider.evaluate`. Exhaustive: match on the three classes."""


class DecisionOutcome(StrEnum):
    """The three kinds of decision, as a bounded value for audit records and metric labels."""

    APPROVED = "approved"
    NEEDS_CONFIRMATION = "needs_confirmation"
    REFUSED = "refused"


def outcome_of(decision: Decision) -> DecisionOutcome:
    """Name the kind of a decision."""
    if isinstance(decision, Approved):
        return DecisionOutcome.APPROVED
    if isinstance(decision, NeedsConfirmation):
        return DecisionOutcome.NEEDS_CONFIRMATION
    return DecisionOutcome.REFUSED


class VerdictRule(StrEnum):
    """Which rule placed one entity in its tier. Stable codes for `policy_explain` and audit."""

    NEVER_RULE = "never_rule"
    NOT_IN_SERVICE_TABLE = "not_in_service_table"
    UNAUDITED_SCENE = "unaudited_scene"
    UNDECLARED_SCRIPT = "undeclared_script"
    OUT_OF_SCOPE = "out_of_scope"
    WITNESS_LABEL = "witness_label"
    WITNESS_SERVICE = "witness_service"
    WITNESS_SCOPE = "witness_scope"
    NO_CLAMP = "no_clamp"
    KEY_ALONE_AREA = "key_alone_area"
    KEY_ALONE_SHARED = "key_alone_shared"
    KEY_ALONE_ROUTINE = "key_alone_routine"


@dataclass(frozen=True, slots=True)
class EntityVerdict:
    """The tier of one target and the rule that put it there.

    Attributes:
        entity_id: The target.
        tier: Its tier; None when it is out of scope or unsupported.
        rule: The rule that decided.
        rule_id: The NEVER rule that matched, for `VerdictRule.NEVER_RULE`.
        clamp: The clamp that bounds a numeric value for this target, when one applies. The reach
            list prints it as the entry's bounds.
    """

    entity_id: EntityId
    tier: Tier | None
    rule: VerdictRule
    rule_id: str | None = None
    clamp: NumericClamp | None = None


@dataclass(frozen=True, slots=True)
class PolicyExplanation:
    """A decision described, never enacted. It contains no approval and nothing executable.

    Attributes:
        outcome: Which of the three decisions the engine would take.
        tier: The request's tier: the strictest of its targets', raised by blast radius.
        reason: The refusal or confirmation reason, when there is one.
        confirmation: Which confirmation would be asked for.
        verdicts: One entry per target.
        policy_serial: The policy document that was applied.
        services: The services that WOULD be called, as names only. Empty when refused.
        adjustment: What a clamp would do to the requested value, when it would change it.
    """

    outcome: DecisionOutcome
    tier: Tier | None
    reason: ReasonCode | None
    confirmation: ConfirmationKind | None
    verdicts: tuple[EntityVerdict, ...]
    policy_serial: int
    services: tuple[HouseService, ...] = ()
    adjustment: ValueAdjustment | None = None


@dataclass(frozen=True, slots=True)
class ReachEntry:
    """One line of the generated key-alone reach list: what a stolen key could do.

    Reviewing the full list for every client is the acceptance test of the tier model.

    Attributes:
        client_id: Whose key.
        entity_id: What it reaches.
        service: Through which service.
        rule: Why it is in reach (own area, shared set, key-alone routine).
        bounds: The clamp on its value, as text (`16..21, 23 when stated`). Always present for a
            service in `CLAMPED_KEY_ALONE_SERVICES`: without a clamp those need a witness.
        routine: The routine that reaches it, for `VerdictRule.KEY_ALONE_ROUTINE`.
    """

    client_id: ClientId
    entity_id: EntityId
    service: HouseService
    rule: VerdictRule
    bounds: str | None = None
    routine: RoutineId | None = None
