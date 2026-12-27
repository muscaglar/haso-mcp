"""Approvals and decisions.

`ApprovedAction` is the only thing the executor runs, and only a policy engine can make one;
`ProposedAction` is what the engine is asked and `Decision` what it answers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.actions import (
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_WITNESS_MAX_ENTITIES,
    ActionKind,
    NumericClamp,
    Tier,
)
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
from haso_house.domain.errors import (
    ForgedApprovalError,
    InvalidValueError,
    SealAlreadyClaimedError,
)
from haso_house.domain.ids import (
    ArgsDigest,
    ClientId,
    DecisionId,
    EntityId,
    IdempotencyKey,
    JsonValue,
    PolicyHash,
    RequestId,
    RoutineId,
    SceneId,
)
from haso_house.domain.lights import LightLook, LookPart
from haso_house.domain.policy import KEY_ALONE_SERVICES
from haso_house.domain.services import HouseService, ServiceCall

# ------------------------------------------------------------------------------------------------
# ApprovedAction: the only thing the executor will run, and the seal that proves its origin.
#
# Three independent guards, each with its own test: construction needs a module-private permit,
# the right to mint is claimed once from an `ApprovalSeal`, and a meta-test limits which modules
# may name either. They guard against mistakes, not against hostile code inside the process.
# ------------------------------------------------------------------------------------------------

_MINT_PERMIT = object()
_KEY_ALONE_REACH = KEY_ALONE_SERVICES | {HouseService.SCRIPT_TURN_ON}
_EVIDENCE_MAX_AGE = timedelta(seconds=MAX_CHALLENGE_TTL_S)
_CLOCK_TOLERANCE = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)

REPLAY_WINDOW_S = 60.0
"""How long the executor answers a repeated (client, idempotency key, digest) from its first run.

The undo memory counts on the same number: an `undo` can be asked again only while it replays.
"""


@dataclass(frozen=True, slots=True)
class ActuationRef:
    """What ties an approval to the call that asked for it; policy never reads it.

    A reused `idempotency_key` with another `args_digest` is refused. `undo_of` names the decision
    an `undo` call reverses, for the audit trail; every other call leaves it None.
    """

    request_id: RequestId
    idempotency_key: IdempotencyKey
    args_digest: ArgsDigest
    undo_of: DecisionId | None = None


class ApprovalSeal:
    """The identity of one approving authority, compared by identity.

    Holding a seal lets a component recognise approvals; only its one `ApprovalMinter` creates them.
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

    The calls carry explicit entity ids and clamped data: what policy checked is what runs.

    Raises:
        ForgedApprovalError: Not minted through an `ApprovalMinter`, the NEVER tier, no entity or
            more than ANY policy can allow (64; 32 on the key alone: the caps in force are the
            engine's to apply), a key-alone action beyond key-alone reach, a script outside
            `run_routine`, or WITNESS evidence that is missing, foreign, not LOCAL or stale.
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
        if self.tier is Tier.NEVER or not 0 < count <= HARD_WITNESS_MAX_ENTITIES:
            raise ForgedApprovalError("no approval exists for the NEVER tier or for such a set")
        services = {call.service for call in self.calls}
        if HouseService.SCRIPT_TURN_ON in services and self.tool is not EntryPoint.RUN_ROUTINE:
            raise ForgedApprovalError("only run_routine can turn a script on")
        if self.tier is Tier.WITNESS:
            self._check_witnessed()
        elif count > HARD_KEY_ALONE_MAX_ENTITIES or not services <= _KEY_ALONE_REACH:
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

    `named_ids` are the ids the caller wrote out itself; ONLY these may be named back in a refusal.
    `look` is what a `set_light` asks for; policy refuses a `set_light` without one.
    """

    kind: ActionKind
    entities: tuple[Entity, ...]
    value: float | str | None = None
    unit: str | None = None
    named_ids: frozenset[EntityId] = frozenset()
    look: LightLook | None = None

    def part_for(self, entity_id: EntityId) -> EntityAction | None:
        """The action that concerns `entity_id`: for one kind of action, this action itself."""
        del entity_id
        return self


@dataclass(frozen=True, slots=True)
class RoutineRun:
    """What `run_routine` proposes: one routine, whose script the engine looks up itself.

    `minutes` is the length of time that was asked for, None when none was. Whether the routine
    takes one, and within which limits, is the engine's to say.
    """

    routine: RoutineId
    minutes: int | None = None


@dataclass(frozen=True, slots=True)
class SceneRun:
    """What running an agent scene proposes: each of its lights to the look it was kept in.

    Every part is an `EntityAction` of ONE light, which policy judges exactly as it judges `act`;
    the strictest tier of the parts is the tier of the run, and nothing is trimmed. The caller
    named a scene, not an entity, so a refusal names nothing back.

    Raises:
        InvalidValueError: No part, a part that is not of exactly one light, or a light twice.
    """

    scene: SceneId
    parts: tuple[EntityAction, ...]

    def __post_init__(self) -> None:
        ids = [part.entities[0].entity_id for part in self.parts if len(part.entities) == 1]
        if not ids or len(ids) != len(self.parts) or len(set(ids)) != len(ids):
            raise InvalidValueError("a scene's run holds one action per light, each light once")

    @property
    def entities(self) -> tuple[Entity, ...]:
        """The scene's lights, in the order of its parts."""
        return tuple(part.entities[0] for part in self.parts)

    @property
    def named_ids(self) -> frozenset[EntityId]:
        """None: whoever runs a scene names the scene, never one of its lights."""
        return frozenset()

    def part_for(self, entity_id: EntityId) -> EntityAction | None:
        """The part that sets `entity_id`; None for a light that is no part of the scene."""
        return next((p for p in self.parts if p.entities[0].entity_id == entity_id), None)


type ProposedWork = EntityAction | RoutineRun | SceneRun
"""The three things a client can ask the house to do. Exhaustive: match on the classes."""


_NO_VOLUMES: Mapping[EntityId, float] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class ProposedAction:
    """A request with its targets resolved, put to the policy engine: everything it may look at.

    Attributes:
        claims: The client's turn claims; they can only raise the tier.
        session_tainted: The SERVER's own view of the session, from the taint mirror.
        dry_run: Nothing will run whatever is decided. Reported, and read by NO rule.
        volumes_before_mute: The SERVER's memory, in percent, of the volume each media player that
            cannot mute had before the server muted it: what an `unmute` of it sets back. An
            `undo` of a mute brings the volumes it read itself, which come first.
    """

    decision_id: DecisionId
    client: Client
    tool: EntryPoint
    claims: TurnClaims
    session_tainted: bool
    work: ProposedWork
    dry_run: bool = False
    volumes_before_mute: Mapping[EntityId, float] = _NO_VOLUMES


@dataclass(frozen=True, slots=True)
class ValueAdjustment:
    """A clamp changed the requested value. Reported to the client in `detail.clamped`."""

    clamp_id: str
    requested: float
    applied: float


type LeftOut = Mapping[EntityId, frozenset[LookPart]]
"""Per target of a `set_light`, the parts of the look it cannot take; only targets with any."""

NOTHING_LEFT_OUT: LeftOut = MappingProxyType({})


def left_out_detail(left_out: LeftOut) -> dict[str, JsonValue]:
    """`left_out` as an answer's `detail` holds it: each entity id, and its parts in order."""
    return {
        entity_id: sorted(part.value for part in parts)
        for entity_id, parts in sorted(left_out.items())
    }


@dataclass(frozen=True, slots=True)
class Approved:
    """Go ahead; `action` is ready for the executor.

    `adjustment` reports the first adjusted target in entity-id order; every call carries its own.
    `left_out` says what of a look a light was not sent, because it cannot show it.
    `volume_unknown` names, sorted, the players that cannot mute an `unmute` sends nothing: the
    server remembers no volume to set back. They are in no call, so `action` does not name them.
    """

    action: ApprovedAction
    adjustment: ValueAdjustment | None = None
    left_out: LeftOut = NOTHING_LEFT_OUT
    volume_unknown: tuple[EntityId, ...] = ()


@dataclass(frozen=True, slots=True)
class NeedsConfirmation:
    """Allowed, but only once confirmed; the caller mints a challenge bound to these values.

    `entity_ids` are sorted: the targets that would be SENT something, as the approval after the
    confirmation names them; `prompt` is the server-authored sentence the client speaks;
    `services` names what would be called, for a dry run's answer.
    """

    decision_id: DecisionId
    kind: ConfirmationKind
    tier: Tier
    entity_ids: tuple[EntityId, ...]
    policy_hash: PolicyHash
    prompt: str
    services: tuple[HouseService, ...] = ()


@dataclass(frozen=True, slots=True)
class Refused:
    """No. `reason` says why; nothing will make the same request succeed.

    `blocked` lists only NEVER targets the caller had named itself (`EntityAction.named_ids`).
    `counted` is how many entities were held against the caps, for the audit trail alone.
    `say` replaces the reason's default sentence where the CAUSE words it (`witness_unavailable`,
    a scene that changed since its review).
    """

    decision_id: DecisionId
    reason: ReasonCode
    tier: Tier | None = None
    blocked: tuple[EntityId, ...] = ()
    counted: int | None = None
    say: str | None = None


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
    VOLUME_UNKNOWN = "volume_unknown"
    UNAUDITED_SCENE = "unaudited_scene"
    SCENE_CHANGED = "scene_changed"
    UNDECLARED_SCRIPT = "undeclared_script"
    OUT_OF_SCOPE = "out_of_scope"
    WITNESS_LABEL = "witness_label"
    WITNESS_SERVICE = "witness_service"
    WITNESS_SCOPE = "witness_scope"
    WITNESS_COLOR = "witness_color"
    NO_CLAMP = "no_clamp"
    KEY_ALONE_AREA = "key_alone_area"
    KEY_ALONE_SHARED = "key_alone_shared"
    KEY_ALONE_ROUTINE = "key_alone_routine"


@dataclass(frozen=True, slots=True)
class EntityVerdict:
    """The tier of one target and the rule that put it there.

    `tier` is None when the target is out of scope or unsupported; `rule_id` names a NEVER rule.
    """

    entity_id: EntityId
    tier: Tier | None
    rule: VerdictRule
    rule_id: str | None = None
    clamp: NumericClamp | None = None


@dataclass(frozen=True, slots=True)
class PolicyExplanation:
    """A decision described, never enacted: it contains no approval and nothing executable.

    `tier` is the strictest of the targets', raised by blast radius; `services` are names only.
    """

    outcome: DecisionOutcome
    tier: Tier | None
    reason: ReasonCode | None
    confirmation: ConfirmationKind | None
    verdicts: tuple[EntityVerdict, ...]
    policy_serial: int
    services: tuple[HouseService, ...] = ()
    adjustment: ValueAdjustment | None = None
    left_out: LeftOut = NOTHING_LEFT_OUT


@dataclass(frozen=True, slots=True)
class ReachEntry:
    """One line of the generated key-alone reach list: what a stolen key could do.

    `bounds` is the clamp as text (`16..21, 23 when stated`); always set for a clamped service.
    Of a routine that takes a length of time it is the limits of that (`15..1440 min`).
    """

    client_id: ClientId
    entity_id: EntityId
    service: HouseService
    rule: VerdictRule
    bounds: str | None = None
    routine: RoutineId | None = None
