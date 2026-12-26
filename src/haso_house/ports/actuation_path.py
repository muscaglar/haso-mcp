"""Ports of the actuation path, in the order a request meets them.

Mirror, resolver, policy, executor and the fast path's planner; then the confirmation path: the
challenge ledger, what became of what was confirmed, the inbox evidence arrives through, and the
witness sources that produce it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import ClassVar, Protocol

from haso_house.domain import (
    ActionKind,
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
    DebouncedPress,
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
    ToolEnvelope,
)
from haso_house.ports.ha import HouseError


class HouseNotSyncedError(HouseError):
    """The registry mirror has not completed a sync since the connection last came up.

    A `HouseError`, because it can also strike between two entities of one execution.
    """


class HouseView(Protocol):
    """Read access to the registry mirror (`haso_house.house_model.HouseModel`)."""

    @property
    def is_synced(self) -> bool:
        """True once registries and states were loaded over the CURRENT connection."""
        ...

    def snapshot(self) -> HouseSnapshot:
        """Return the current immutable picture of the house. Cheap; never blocks.

        Raises:
            HouseNotSyncedError: No sync has completed since the last (re)connect.
        """
        ...


class TargetLookup(Protocol):
    """From what a person said to concrete entities (`haso_house.resolver.TargetResolver`)."""

    def resolve(
        self,
        selector: TargetSelector,
        client: Client,
        snapshot: HouseSnapshot,
        *,
        kind: ActionKind | None = None,
    ) -> Resolution:
        """Resolve `selector` to EVERY entity it names. Pure; never raises; NEVER truncates.

        A selector without an area means `client.area`. No permission is applied: that is
        policy's job. With the `kind` of the action asked for, a selector that only DESCRIBES (no
        ids, no domain) means the entities that action can act on, a scene only by its name; when
        nothing is left the matches are handed on unchanged, for policy to refuse.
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

        Pass the entities the client may read (`PolicyDecider.readable`). The result is cut to
        `request.limit`, and says so through `total`.
        """
        ...


class PolicyDecider(Protocol):
    """The gate (`haso_house.policy.engine.PolicyEngine`). Pure: no I/O, only an injected clock.

    It is the only component able to mint an `ApprovedAction`.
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

        `ref` is copied into an approval; no decision depends on it. `proof` comes with the second
        evaluation, after a challenge was consumed; the policy hash does not depend on it.
        """
        ...

    def readable(
        self, client: Client, entities: Sequence[Entity], snapshot: HouseSnapshot
    ) -> tuple[Entity, ...]:
        """Return, in order, the entities this client may READ. Deny by default.

        Readable means inside the client's key-alone or witness scope, with no NEVER rule matching.
        `snapshot` says which areas the house has, which is what a scope of ALL areas means.
        """
        ...


class PolicyExplainer(Protocol):
    """Evaluation for operators: describes a decision and can never enact one."""

    def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
        """Return the tier, outcome and per-entity rule the engine would apply. Never raises."""
        ...


class IdempotencyConflictError(HasoError):
    """An idempotency key was reused by the same client with different arguments."""


class ActionRunner(Protocol):
    """Runs approved actions (`haso_house.executor.Executor`). The only `ServiceCaller` caller."""

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Run every call of `action`, one per entity, and report each outcome in dispatch order.

        A failing entity never stops the others and never raises. The run is a task the RUNNER
        owns, shielded from the caller's cancellation; its `aclose` drains it. The same client,
        key and arguments within 60 seconds return the stored report with `replayed=True`.

        Raises:
            ForgedApprovalError: The action was not minted under the seal this runner trusts.
            IdempotencyConflictError: The key was already used with other arguments.
            HouseUnavailableError: The runner's `aclose` has begun; nothing was called.
        """
        ...

    def when_ended(
        self, action: ApprovedAction, tell: Callable[[ExecutionReport | None], None]
    ) -> None:
        """Have `tell` called, once, when the run that `execute(action)` began has ended.

        For a caller that is cancelled while the run goes on. None: that run left no report.
        """
        ...


class UtterancePlanner(Protocol):
    """The fast path's front half (`haso_house.fast_path`): a sentence to a concrete plan."""

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Recognise WITHOUT executing, then keep only candidates the real handler would accept.

        Raises:
            HouseError: Any of the three that `HaLink.ask` raises; they are not swallowed.
        """
        ...


# The confirmation path is in-process state on one event loop (the server runs one worker), so the
# synchronous methods below are atomic: nothing else runs between two statements with no `await`.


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


class ChallengeBusyError(ChallengeError):
    """The client has a WITNESS challenge open for ANOTHER session; nothing new is opened.

    A press confirms the client's one open WITNESS challenge. Were another session allowed to
    replace it, a second holder of the same key could have a person's press confirm its request.
    """

    reason = ReasonCode.CHALLENGE_MINT_LIMITED


class ChallengeLedger(Protocol):
    """Pending confirmations, as the use cases see them (`haso_house.challenges.ChallengeBook`).

    An allow-list: an id the ledger does not hold is refused. At most one is pending per client.
    """

    # Named `issue` because a meta-test reserves `.mint(` for `ApprovalMinter`.
    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        """Mint a challenge with an unguessable id and the policy's time limit as its deadline.

        Any challenge the client still had pending is cancelled. Ask `RateLimiter.try_mint` first.

        Raises:
            ChallengeBusyError: The client has a live WITNESS challenge of another session, or of
                none. It stays open, and nothing is minted.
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
        """Wait up to `timeout_s` seconds, never past the deadline, for evidence to be accepted.

        False also means the challenge is no longer pending. Cancelling the waiter leaves nothing
        behind.
        """
        ...

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        """Close the challenge for good and return it with its proof. Single use.

        Raises:
            ChallengeUnknownError: Not pending (already consumed, cancelled, superseded).
            ChallengeExpiredError: The deadline has passed.
            ChallengeMismatchError: A WITNESS challenge that holds no evidence.
        """
        ...

    def cancel(self, challenge_id: ChallengeId) -> None:
        """Drop a challenge: the person declined, or the client was revoked. Unknown ids pass."""
        ...

    def take_press_again(self, challenge_id: ChallengeId) -> bool:
        """Whether the round that ends now says "Press once more.". True ONCE per challenge."""
        ...


class ConfirmedWords(Protocol):
    """What became of a call somebody said yes to (`haso_house.usecases.AnswerMemory`).

    For the same yes sent again, because its answer was lost: "I've left things as they are" would
    be untrue of a call that was carried out. In words only, and for one replay window.
    """

    def underway(self, client_id: ClientId, ref: ActuationRef) -> AbstractContextManager[None]:
        """Hold this from the moment the yes is used up until `keep_words`."""
        ...

    def keep_words(self, client_id: ClientId, ref: ActuationRef, answer: ToolEnvelope) -> None:
        """Keep what the call was answered."""
        ...

    def told(self, client_id: ClientId, ref: ActuationRef) -> str | None:
        """What to say to the very same call now; None: nothing ran that anybody remembers."""
        ...


class EvidenceInbox(Protocol):
    """Where the witness watcher hands in what it saw: evidence, or a press that came too soon.

    Implemented by the same `ChallengeBook` as the ledger.
    """

    def offer(self, evidence: Evidence) -> bool:
        """Hand in evidence. Returns whether a pending challenge accepted it.

        Only that client's pending WITNESS challenge accepts it, and only when it was minted
        strictly before `evidence.observed_at` and its deadline is after it.
        """
        ...

    def debounced(self, press: DebouncedPress) -> None:
        """Hand in a press that ONLY the debounce rejected. It confirms nothing.

        That client's pending WITNESS challenge, if the press fell inside its window, stays open
        and unchanged; its held round ends, and says "Press once more." once.
        """
        ...


class WitnessSource(Protocol):
    """A kind of witness: turns something the SERVER saw into `Evidence`.

    v0.1 has one, `haso_house.witness.EntityEdgeWitness`. A source decides only whether an event
    is genuine; whether a challenge is waiting for it, and in time, is the ledger's decision.
    """

    @property
    def kind(self) -> EvidenceKind:
        """The kind of evidence this source produces."""
        ...

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | DebouncedPress | None:
        """Return evidence when `event` is a genuine confirmation for one of `clients`, else None.

        A `DebouncedPress` is a confirmation that was genuine and came too soon: no evidence.
        Never raises: an event that cannot be confirmed with Home Assistant is rejected.
        """
        ...
