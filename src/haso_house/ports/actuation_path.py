"""Ports of the actuation path: mirror, resolver, policy, executor and the fast path's planner.

These are the interfaces the application services compose, in the order a request meets them:

    HouseView -> TargetLookup -> PolicyDecider -> ActionRunner        (act, run_routine)
    UtterancePlanner, then the same from PolicyDecider onwards        (handle_utterance)

Resolution and policy are pure functions of a `HouseSnapshot`. That is what makes "the ids that
were checked are the ids that run" provable: both steps are handed the same object.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from haso_house.domain.actions import TargetSelector
from haso_house.domain.approved import ActuationRef, ApprovedAction
from haso_house.domain.clients import Client
from haso_house.domain.decisions import Decision, PolicyExplanation, ProposedAction
from haso_house.domain.entities import Entity
from haso_house.domain.errors import HasoError
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.resolution import FindRequest, FindResult, Resolution
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.ha_link import HouseError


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
        dead entities cost fifteen seconds, not sixty), and outcomes are reported in dispatch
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
