"""Ports of the actuation path, in the order a request meets them.

Mirror, resolver, policy, executor and the fast path's planner; then the confirmation path: the
challenge ledger, the inbox evidence arrives through, and the witness sources that produce it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Protocol

from haso_house.domain import (
    ActuationRef,
    ApprovedAction,
    ArgsDigest,
    Challenge,
    ChallengeBinding,
    ChallengeId,
    Client,
    ClientId,
    ConfirmationProof,
    ConfirmedChallenge,
    Decision,
    Entity,
    EntryPoint,
    Evidence,
    EvidenceKind,
    ExecutionReport,
    FastPathMiss,
    FastPathPlan,
    FindRequest,
    FindResult,
    HasoError,
    HouseSnapshot,
    PolicyExplanation,
    ProposedAction,
    ReasonCode,
    Resolution,
    StateChanged,
    TargetSelector,
)
from haso_house.ports.ha import HouseError

# ------------------------------------------------------------------------------------------------
# Ports of the actuation path: mirror, resolver, policy, executor and the fast path's planner.
#
# These are the interfaces the application services compose, in the order a request meets them:
#
#     HouseView -> TargetLookup -> PolicyDecider -> ActionRunner        (act, run_routine)
#     UtterancePlanner, then the same from PolicyDecider onwards        (handle_utterance)
#
# Resolution and policy are pure functions of a `HouseSnapshot`. That is what makes "the ids that
# were checked are the ids that run" provable: both steps are handed the same object.
# ------------------------------------------------------------------------------------------------


class HouseNotSyncedError(HouseError):
    """The registry mirror has not completed a sync since the connection last came up.

    Nothing may be resolved, evaluated or actuated on a picture of the house that might predate a
    rename. Use cases answer `unavailable` with reason `house_not_synced`. It is a `HouseError`
    because it can also strike in the middle of an execution, when Home Assistant restarts
    between two entities: the executor reports that entity as `CallStatus.UNAVAILABLE`.
    """


class HouseView(Protocol):
    """Read access to the registry mirror (`haso_house.house_model.HouseModel`)."""

    @property
    def is_synced(self) -> bool:
        """True once registries and states were loaded over the CURRENT connection."""
        ...

    def snapshot(self) -> HouseSnapshot:
        """Return the current immutable picture of the house. Cheap; never blocks.

        Callers take ONE snapshot per request and pass it along, so a request never sees the
        house change halfway through.

        Raises:
            HouseNotSyncedError: No sync has completed since the last (re)connect.
        """
        ...


class TargetLookup(Protocol):
    """From what a person said to concrete entities (`haso_house.resolver.TargetResolver`)."""

    def resolve(
        self, selector: TargetSelector, client: Client, snapshot: HouseSnapshot
    ) -> Resolution:
        """Resolve `selector` to EVERY entity it names. Pure; never raises; NEVER truncates.

        A selector without an area means the caller's own room, taken from `client.area` and
        from nowhere else. Resolution applies no permission: an out-of-scope entity resolves
        like any other and is then refused by policy, without being named to the client.
        """
        ...

    def find(
        self,
        request: FindRequest,
        client: Client,
        searchable: Sequence[Entity],
        snapshot: HouseSnapshot,
    ) -> FindResult:
        """Search names and aliases among `searchable` ONLY, best match first. Pure; never raises.

        The caller passes the entities the client may read (`PolicyDecider.readable` over the
        snapshot), so filtering happens BEFORE ranking and cutting: a readable match can never be
        pushed out by unreadable ones, and `total` never counts something the caller may not
        know about. Unlike `resolve`, the result is cut to `request.limit`, and says so through
        `total`. `snapshot` supplies areas and their aliases.
        """
        ...


class PolicyDecider(Protocol):
    """The gate (`haso_house.policy.engine.PolicyEngine`). Pure: no I/O, only an injected clock.

    It is the only component able to mint an `ApprovedAction`. Speaker identity cannot reach it:
    no input type has a field for one.
    """

    @property
    def serial(self) -> int:
        """The serial of the policy document in force; reported by `node_hello`."""
        ...

    def evaluate(
        self,
        proposal: ProposedAction,
        ref: ActuationRef,
        snapshot: HouseSnapshot,
        proof: ConfirmationProof | None = None,
    ) -> Decision:
        """Place the proposal in a tier and decide. Never raises for a well-typed proposal.

        `ref` is copied into an approval and is otherwise ignored: no decision depends on it.

        Without `proof`: `Approved` for a KEY_ALONE request that needs no question, a
        `NeedsConfirmation` otherwise, `Refused` for oversized, out-of-scope, NEVER, tainted or
        unsupported requests (checked in that order, so that a refusal never names a target the
        caller could not already see). With `proof` (the second evaluation, after a challenge
        was consumed): `Approved` when the proof is strong enough for the tier, else `Refused`
        with `challenge_mismatch`. Strong enough means: for WITNESS, `Evidence` of THIS client,
        observed on THIS client's pinned witness, of LOCAL origin; a `SoftConfirmation` only ever
        for KEY_ALONE. The policy hash does not depend on `proof`, so the caller can compare the
        two evaluations.
        """
        ...

    def readable(self, client: Client, entities: Sequence[Entity]) -> tuple[Entity, ...]:
        """Return, in order, the entities this client may READ. Deny by default.

        An entity is readable when it is inside the client's key-alone or witness scope and no
        NEVER rule matches it. Operators read through their own mount and are not filtered here.
        """
        ...


class PolicyExplainer(Protocol):
    """Evaluation for operators: describes a decision and can never enact one.

    Implemented by the policy engine, but handed to `policy_explain` as THIS type, which has no
    way to produce an `ApprovedAction` and no reference to an executor.
    """

    def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
        """Return the tier, outcome and per-entity rule the engine would apply. Never raises."""
        ...


class IdempotencyConflictError(HasoError):
    """An idempotency key was reused by the same client with different arguments."""


class ActionRunner(Protocol):
    """Runs approved actions (`haso_house.executor.Executor`). The only `ServiceCaller` caller."""

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Run every call of `action`, one call per entity, and report each outcome.

        Each entity's call is bounded by a 5 second timeout, at most four run at once (so twelve
        dead entities cost fifteen seconds, not sixty, plus at most two for the EXECUTION record),
        and outcomes are reported in dispatch
        order. A failure of one entity never stops the others and never raises; it is an
        `EntityOutcome`. The same client, idempotency key and arguments within 60 seconds return
        the stored report with `replayed=True` and call nothing.

        The run is shielded from the caller's cancellation: a client that hangs up does not leave
        half a routine done. The run is a task the RUNNER owns (its `aclose` drains it at
        shutdown), and the runner writes the EXECUTION audit record itself, inside that task, so
        the record exists even when nobody is left to receive the report. A failure to write it is
        logged and counted; the report stands.

        Raises:
            ForgedApprovalError: The action was not minted under the seal this runner trusts.
            IdempotencyConflictError: The key was already used with other arguments.
            HouseUnavailableError: The runner's `aclose` has begun; nothing was called.
        """
        ...


class UtterancePlanner(Protocol):
    """The fast path's front half (`haso_house.fast_path`): a sentence to a concrete plan."""

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Recognise WITHOUT executing, then keep only candidates the real handler would accept.

        The plan carries explicit entities. From there the sentence is treated exactly like an
        `act` call: policy, then the executor. House errors are not swallowed. The device of
        `client.anchor`, when it resolves, gives the recogniser the caller's area.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the recognition request.
            HaRequestTimeoutError: No reply in time.
        """
        ...


# ------------------------------------------------------------------------------------------------
# Ports of the confirmation path: the challenge ledger and the inbox evidence arrives through.
#
# All of it is in-process state on one event loop (the server runs exactly one worker), so the
# synchronous methods here are atomic by construction: nothing else runs between two statements
# that have no `await` between them.
# ------------------------------------------------------------------------------------------------


class ChallengeError(HasoError):
    """Base of the ways a confirmation retry can fail; `reason` is the refusal it earns."""

    reason: ClassVar[ReasonCode] = ReasonCode.CHALLENGE_UNKNOWN


class ChallengeUnknownError(ChallengeError):
    """No such pending challenge: never issued, consumed, cancelled or superseded."""


class ChallengeExpiredError(ChallengeError):
    """The challenge's deadline has passed. The ledger's clock is the only authority on that."""

    reason = ReasonCode.CHALLENGE_EXPIRED


class ChallengeMismatchError(ChallengeError):
    """The retry does not fit the challenge.

    It came from another client, through another tool or with other arguments; or the challenge
    was asked to close without the confirmation its kind needs.
    """

    reason = ReasonCode.CHALLENGE_MISMATCH


class ChallengeRoundsExceededError(ChallengeError):
    """The challenge was retried more often than `MAX_CHALLENGE_ROUNDS`."""

    reason = ReasonCode.CHALLENGE_ROUNDS_EXCEEDED


class ChallengeLedger(Protocol):
    """Pending confirmations, as the use cases see them (`haso_house.challenges.ChallengeBook`).

    An allow-list, not a consumed-set: an id the ledger does not hold is refused, whatever the
    client presents. At most one challenge is pending per client. The ledger is also the ONLY
    source of a confirmation proof: `consume` hands back the evidence the ledger itself accepted,
    so a caller cannot present evidence of its own.
    """

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Mint a challenge with an unguessable id and the policy's time limit as its deadline.

        Any challenge the same client still had pending is cancelled: the newest request wins.
        The mint-rate cap is the caller's job (`RateLimiter.try_mint`), asked for first. The
        method is called `issue` because a meta-test reserves `.mint(` for `ApprovalMinter`.
        """
        ...

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        """Return the pending challenge a retry refers to, and count the round.

        Raises:
            ChallengeUnknownError: The ledger holds no such challenge.
            ChallengeExpiredError: Its deadline has passed (it is dropped).
            ChallengeMismatchError: Client, tool or argument digest differ from the binding.
            ChallengeRoundsExceededError: Too many retries (it is dropped).
        """
        ...

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        """Wait up to `timeout_s`, and never past the deadline, for evidence to be accepted.

        Returns True at once when the challenge already holds evidence, and False on timeout, at
        the deadline, or when the challenge is no longer pending. The wait runs on the injected
        clock; cancelling the waiter leaves nothing behind.
        """
        ...

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and return it with its proof. Single use.

        A WITNESS challenge closes only when it holds accepted evidence, which becomes the proof.
        A SOFT challenge is closed by the use case once the client answered yes; the ledger
        stamps the `SoftConfirmation` itself. The caller then re-resolves, re-evaluates with the
        proof, and refuses when the policy hash or the entity ids differ from the binding.

        Raises:
            ChallengeUnknownError: Not pending (already consumed, cancelled, superseded).
            ChallengeExpiredError: The deadline has passed.
            ChallengeMismatchError: A WITNESS challenge that holds no evidence.
        """
        ...

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Drop a challenge: the person declined, or the client was revoked. Unknown ids pass."""
        ...


class EvidenceInbox(Protocol):
    """Where the witness watcher hands in what it saw. Implemented by the same `ChallengeBook`.

    A separate port on purpose: the watcher can offer evidence and do nothing else. It cannot
    issue, read or consume a challenge.
    """

    def offer(self, evidence: Evidence) -> bool:
        """Hand in evidence. Returns whether a pending challenge accepted it.

        It is accepted only by a pending WITNESS challenge of `evidence.client_id` whose mint is
        strictly before `evidence.observed_at` and whose deadline is after it. A press BEFORE the
        request therefore proves nothing, and a SOFT challenge never takes evidence.
        """
        ...


# ------------------------------------------------------------------------------------------------
# The witness source port: one way of turning something the SERVER saw into `Evidence`.
# ------------------------------------------------------------------------------------------------


class WitnessSource(Protocol):
    """A kind of witness. v0.1 has one: `haso_house.witness.EntityEdgeWitness`.

    The witness watcher feeds every state change to every source and offers whatever evidence
    comes back to the challenge ledger. A source decides only whether an event is GENUINE
    evidence for some client. Whether a challenge is waiting for it, and whether it came after
    the mint and before the deadline, is the ledger's decision. Later kinds (a Zigbee remote, a
    phone approval) are new implementations of this port, not changes to the watcher.
    """

    @property
    def kind(self) -> EvidenceKind:
        """The kind of evidence this source produces."""
        ...

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        """Return evidence when `event` is a genuine confirmation for one of `clients`, else None.

        A pin belongs to exactly one client (the clients document refuses a shared one), so an
        event can be evidence for at most one of them.

        The rules for an entity edge, ALL of which must hold: the entity is the one pinned to the
        client by platform and unique id (never by entity id); the change is from exactly `off`
        to exactly `on`; the entity had been `off`, hence available, for at least 10 seconds
        before; Home Assistant reports the event's origin as LOCAL; and Home Assistant, asked
        directly, agrees the state is `on`. Nothing a client sent is ever looked at.

        A rejected event is logged and counted with the rule that failed. Failing to reach Home
        Assistant for the last check rejects the event: this method does not raise.
        """
        ...
