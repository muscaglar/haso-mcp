"""ApprovedAction: the only thing the executor will run, and the seal that proves its origin.

The rule this module enforces: NOTHING BUT A POLICY ENGINE CAN MAKE AN `ApprovedAction` THAT AN
EXECUTOR ACCEPTS. It is enforced in three independent ways, each with a test that goes red when the
guard is removed:

1. Construction needs a module-private permit. `ApprovedAction(...)` called from anywhere else
   raises `ForgedApprovalError`, and so does `dataclasses.replace` on an existing action. The
   class is frozen, so an action cannot be edited after the fact either.
2. The right to mint belongs to an `ApprovalSeal` and can be claimed exactly once. The composition
   root creates the seal, claims the `ApprovalMinter` for the policy engine, and gives the executor
   the seal alone, which can verify (`covers`) but never mint. An action minted under any other
   seal is not covered, and the executor refuses it.
3. A meta-test asserts that the permit, `claim_minter` and `.mint(` are referenced only in this
   module, the composition root, the policy engine and the test helpers.

This guards against mistakes (a tool handler that builds its own approval, a refactor that skips
the engine), not against hostile code already running inside the process, which Python cannot stop.
"""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from datetime import datetime, timedelta

from haso_house.domain.challenges import MAX_CHALLENGE_TTL_S
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.errors import ForgedApprovalError, SealAlreadyClaimedError
from haso_house.domain.evidence import ConfirmationProof, EventOrigin, Evidence
from haso_house.domain.ids import (
    ArgsDigest,
    ClientId,
    DecisionId,
    EntityId,
    IdempotencyKey,
    PolicyHash,
    RequestId,
)
from haso_house.domain.policy_rules import KEY_ALONE_SERVICES
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.tiers import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, Tier

_MINT_PERMIT = object()
_KEY_ALONE_REACH = KEY_ALONE_SERVICES | {HouseService.SCRIPT_TURN_ON}
_EVIDENCE_MAX_AGE = timedelta(seconds=MAX_CHALLENGE_TTL_S)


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
        if not timedelta(0) <= age <= _EVIDENCE_MAX_AGE:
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
