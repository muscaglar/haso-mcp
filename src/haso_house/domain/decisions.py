"""Approvals and decisions.

`ApprovedAction` is the only thing the executor will run, and only a policy engine can make one.
The second half is what the engine is asked (`ProposedAction`) and the three things it can answer.
"""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from haso_house.domain.actions import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, ActionKind, Tier
from haso_house.domain.calls import EntryPoint, TurnClaims
from haso_house.domain.challenges import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    MAX_CHALLENGE_TTL_S,
    ConfirmationKind,
    ConfirmationProof,
    EventOrigin,
    Evidence,
)
from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity
from haso_house.domain.envelope import ReasonCode
from haso_house.domain.errors import ForgedApprovalError, SealAlreadyClaimedError
from haso_house.domain.ids import (
    ArgsDigest,
    ClientId,
    DecisionId,
    EntityId,
    IdempotencyKey,
    PolicyHash,
    RequestId,
    RoutineId,
)
from haso_house.domain.policy import KEY_ALONE_SERVICES, NumericClamp
from haso_house.domain.services import HouseService, ServiceCall

# ------------------------------------------------------------------------------------------------
# ApprovedAction: the only thing the executor will run, and the seal that proves its origin.
#
# The rule this module enforces: NOTHING BUT A POLICY ENGINE CAN MAKE AN `ApprovedAction` THAT AN
# EXECUTOR ACCEPTS. It is enforced in three independent ways, each with a test that goes red when
# the guard is removed:
#
# 1. Construction needs a module-private permit. `ApprovedAction(...)` called from anywhere else
# raises `ForgedApprovalError`, and so does `dataclasses.replace` on an existing action. The class
# is frozen, so an action cannot be edited after the fact either. 2. The right to mint belongs to
# an `ApprovalSeal` and can be claimed exactly once. The composition root creates the seal, claims
# the `ApprovalMinter` for the policy engine, and gives the executor the seal alone, which can
# verify (`covers`) but never mint. An action minted under any other seal is not covered, and the
# executor refuses it. 3. A meta-test asserts that the permit, `claim_minter` and `.mint(` are
# referenced only in this module, the composition root, the policy engine and the test helpers.
#
# This guards against mistakes (a tool handler that builds its own approval, a refactor that skips
# the engine), not against hostile code already running inside the process, which Python cannot
# stop.
# ------------------------------------------------------------------------------------------------

_MINT_PERMIT = object()
_KEY_ALONE_REACH = KEY_ALONE_SERVICES | {HouseService.SCRIPT_TURN_ON}
_EVIDENCE_MAX_AGE = timedelta(seconds=MAX_CHALLENGE_TTL_S)
_CLOCK_TOLERANCE = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)


@dataclass(frozen=True, slots=True)
class ActuationRef:
    """What ties an approval to the call that asked for it. Policy never reads it.

    Attributes:
        request_id: The inbound request; lets the executor's audit record name it.
        idempotency_key: The client's key for this actuation.
        args_digest: Digest of the tool arguments; a reused key with another digest is refused.
    """

    request_id: RequestId
    idempotency_key: IdempotencyKey
    args_digest: ArgsDigest


class ApprovalSeal:
    """The identity of one approving authority. Compared by identity, never by value.

    Holding a seal lets a component RECOGNISE approvals (`covers`). Only the single
    `ApprovalMinter` claimed from it can CREATE them.
    """

    __slots__ = ("_claimed",)

    def __init__(self) -> None:
        self._claimed = False

    def claim_minter(self) -> ApprovalMinter:
        """Hand out the minting right. Works once per seal.

        Raises:
            SealAlreadyClaimedError: The right was already claimed by someone else.
        """
        if self._claimed:
            raise SealAlreadyClaimedError("this seal's minting right was already claimed")
        self._claimed = True
        return ApprovalMinter(self, _MINT_PERMIT)

    def covers(self, action: ApprovedAction) -> bool:
        """Whether `action` was minted under this very seal."""
        return action.seal is self


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovedAction:
    """A decision to act, with the exact service calls to make. Immutable and unforgeable.

    The calls carry explicit entity ids and already-clamped data, so what policy checked is what
    runs. The invariants below hold for every instance, whoever minted it:

    - the tier is KEY_ALONE or WITNESS, never NEVER;
    - a WITNESS action carries `Evidence`; a soft confirmation is never enough for it;
    - that evidence belongs to THIS client, is of LOCAL origin, and was observed no more than
      one challenge lifetime before the approval and not after it;
    - a KEY_ALONE action touches at most 6 entities, through key-alone services only;
    - a script is turned on only by `run_routine`, never by `act` or the fast path;
    - no action touches more than 12 entities, or none.

    Attributes:
        decision_id: The evaluation that produced it.
        client_id: The client it was approved for; part of the idempotency cache key.
        tool: The tool that was called.
        tier: The tier the request was placed in.
        calls: The service calls to make, in order.
        ref: The call that asked for it: request id, idempotency key and argument digest.
        policy_hash: Everything the decision depended on.
        approved_at: When the engine approved (UTC).
        proof: The confirmation that unlocked it; None when the key alone sufficed.
        seal: The authority that minted it. Executors refuse an action their seal does not cover.
    """

    decision_id: DecisionId
    client_id: ClientId
    tool: EntryPoint
    tier: Tier
    calls: tuple[ServiceCall, ...]
    ref: ActuationRef
    policy_hash: PolicyHash
    approved_at: datetime
    proof: ConfirmationProof | None = None
    seal: ApprovalSeal = field(repr=False, compare=False)
    permit: InitVar[object] = None

    def __post_init__(self, permit: object) -> None:
        if permit is not _MINT_PERMIT:
            raise ForgedApprovalError("an ApprovedAction can only be minted by a policy engine")
        count = len(self.entity_ids)
        if self.tier is Tier.NEVER or not 0 < count <= WITNESS_MAX_ENTITIES:
            raise ForgedApprovalError("no approval exists for the NEVER tier or for such a set")
        services = {call.service for call in self.calls}
        if HouseService.SCRIPT_TURN_ON in services and self.tool is not EntryPoint.RUN_ROUTINE:
            raise ForgedApprovalError("only run_routine can turn a script on")
        if self.tier is Tier.WITNESS:
            self._check_witnessed()
        elif count > KEY_ALONE_MAX_ENTITIES or not services <= _KEY_ALONE_REACH:
            raise ForgedApprovalError("this action is wider than the key alone can reach")

    def _check_witnessed(self) -> None:
        proof = self.proof
        if not isinstance(proof, Evidence):
            raise ForgedApprovalError("a WITNESS action needs witnessed evidence")
        if proof.client_id != self.client_id or proof.origin is not EventOrigin.LOCAL:
            raise ForgedApprovalError("the evidence is not this client's, or is not LOCAL")
        age = self.approved_at - proof.observed_at
        if not -_CLOCK_TOLERANCE <= age <= _EVIDENCE_MAX_AGE:
            raise ForgedApprovalError("the evidence is stale, or is from the future")

    @property
    def entity_ids(self) -> tuple[EntityId, ...]:
        """Every distinct entity the action touches, sorted."""
        return tuple(sorted({entity_id for call in self.calls for entity_id in call.entity_ids}))


class ApprovalMinter:
    """The right to create `ApprovedAction`s under one seal. Owned by the policy engine.

    Obtain it with `ApprovalSeal.claim_minter`; constructing one directly raises.
    """

    __slots__ = ("_seal",)

    def __init__(self, seal: ApprovalSeal, permit: object) -> None:
        if permit is not _MINT_PERMIT:
            raise ForgedApprovalError("claim the minter from its seal; do not construct one")
        self._seal = seal

    def mint(
        self,
        *,
        decision_id: DecisionId,
        client_id: ClientId,
        tool: EntryPoint,
        tier: Tier,
        calls: tuple[ServiceCall, ...],
        ref: ActuationRef,
        policy_hash: PolicyHash,
        approved_at: datetime,
        proof: ConfirmationProof | None = None,
    ) -> ApprovedAction:
        """Create an approval under this minter's seal.

        Raises:
            ForgedApprovalError: The arguments break an `ApprovedAction` invariant.
        """
        return ApprovedAction(
            decision_id=decision_id,
            client_id=client_id,
            tool=tool,
            tier=tier,
            calls=calls,
            ref=ref,
            policy_hash=policy_hash,
            approved_at=approved_at,
            proof=proof,
            seal=self._seal,
            permit=_MINT_PERMIT,
        )


# ------------------------------------------------------------------------------------------------
# Policy decisions: what the engine is asked, and the three things it can answer.
# ------------------------------------------------------------------------------------------------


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
    """Go ahead. `action` is ready for the executor.

    `adjustment` reports the first adjusted target in entity-id order: a clamp pinned to one
    entity can adjust two targets of one request differently, and every call carries its own.
    """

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
