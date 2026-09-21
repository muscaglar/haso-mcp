"""The shared port doubles, each made to write down WHEN it was asked.

The actuation path is an ORDER, so its tests assert on one journal that every collaborator writes
to. Each class below is the shared double from `haso_house.testing` with a journal entry added and
nothing else changed. Three of them also open the span the real collaborator opens, which is how a
test sees the context the use case had bound at that moment.
"""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager

from haso_house.domain.actions import TargetSelector
from haso_house.domain.approved import ActuationRef, ApprovedAction
from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.challenges import Challenge, ChallengeBinding, ConfirmedChallenge
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.decisions import Decision, ProposedAction
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.ids import ArgsDigest, ChallengeId, ClientId, EntityId
from haso_house.domain.recognition import FastPathMiss, FastPathPlan
from haso_house.domain.resolution import Resolution
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.turn import TurnClaims
from haso_house.ports.clock import Clock
from haso_house.ports.ids import IdSource
from haso_house.ports.stores import AuditWriteError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.testing.fake_challenge_ledger import FakeChallengeLedger
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_guard import OpenLimiter, RecordingCallGuard, RecordingTaintLedger
from haso_house.testing.scripted_policy import RecordingRunner, ScriptedPlanner, ScriptedPolicy
from haso_house.testing.static_clients import StaticClientDirectory
from haso_house.testing.static_house import SimpleLookup, StaticHouseView

type Journal = list[str]
"""What the collaborators were asked for, in the order they were asked."""


class JournalingGuard(RecordingCallGuard):
    """Notes `admit` (with its charge flag), `charge` and `conclude`."""

    def __init__(self, journal: Journal) -> None:
        super().__init__()
        self._journal = journal

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        self._journal.append("admit" if charge else "admit:free")
        return super().admit(ctx, charge=charge)

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        self._journal.append("charge")
        return super().charge(ctx)

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
    ) -> ToolEnvelope:
        self._journal.append("conclude")
        return await super().conclude(ctx, envelope, started, tainted=tainted, text=text)


class JournalingTaint(RecordingTaintLedger):
    """Notes `observe`."""

    def __init__(self, journal: Journal) -> None:
        super().__init__()
        self._journal = journal

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        self._journal.append("observe")
        return super().observe(client_id, claims)


class JournalingClients(StaticClientDirectory):
    """Notes `get`: the second look at the client after a wait."""

    def __init__(self, document: ClientsDocument, clock: Clock, journal: Journal) -> None:
        super().__init__(document, clock)
        self._journal = journal

    def get(self, client_id: ClientId) -> Client | None:
        self._journal.append("client")
        return super().get(client_id)


class JournalingHouse(StaticHouseView):
    """Notes `snapshot`."""

    def __init__(self, snapshot: HouseSnapshot | None, journal: Journal) -> None:
        super().__init__(snapshot)
        self._journal = journal

    def snapshot(self) -> HouseSnapshot:
        self._journal.append("snapshot")
        return super().snapshot()


class JournalingLookup(SimpleLookup):
    """Notes `resolve`, and remembers which client it was asked to resolve for."""

    def __init__(self, journal: Journal) -> None:
        self._journal = journal
        self.asked_for: list[Client] = []

    def resolve(
        self, selector: TargetSelector, client: Client, snapshot: HouseSnapshot
    ) -> Resolution:
        self._journal.append("resolve")
        self.asked_for.append(client)
        return super().resolve(selector, client, snapshot)


class JournalingPlanner(ScriptedPlanner):
    """Notes `plan`."""

    def __init__(self, journal: Journal) -> None:
        super().__init__()
        self._journal = journal

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        self._journal.append("plan")
        return await super().plan(text, language, client, snapshot)


class JournalingPolicy(ScriptedPolicy):
    """Notes `evaluate`, inside the `policy.evaluate` span the real engine opens."""

    def __init__(self, journal: Journal, telemetry: Telemetry) -> None:
        super().__init__()
        self._journal = journal
        self._telemetry = telemetry

    def evaluate(
        self,
        proposal: ProposedAction,
        ref: ActuationRef,
        snapshot: HouseSnapshot,
        proof: ConfirmationProof | None = None,
    ) -> Decision:
        self._journal.append("evaluate")
        with self._telemetry.span(SpanName.POLICY_EVALUATE):
            return super().evaluate(proposal, ref, snapshot, proof)


class JournalingRunner(RecordingRunner):
    """Notes `execute`, inside the `executor.execute` span the real executor opens."""

    def __init__(
        self, clock: Clock, journal: Journal, telemetry: Telemetry, failing: Iterable[EntityId] = ()
    ) -> None:
        super().__init__(clock, failing)
        self._journal = journal
        self._telemetry = telemetry

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        self._journal.append("execute")
        with self._telemetry.span(SpanName.EXECUTOR_EXECUTE):
            return await super().execute(action)


class JournalingLimiter(OpenLimiter):
    """Notes `try_mint`."""

    def __init__(self, journal: Journal) -> None:
        super().__init__()
        self._journal = journal

    def try_mint(self, client: Client) -> bool:
        self._journal.append("try_mint")
        return super().try_mint(client)


class JournalingLedger(FakeChallengeLedger):
    """Notes every ledger call; the long-poll runs inside the ledger's `challenge.wait` span."""

    def __init__(self, clock: Clock, ids: IdSource, journal: Journal, telemetry: Telemetry) -> None:
        super().__init__(clock, ids)
        self._journal = journal
        self._telemetry = telemetry
        self._housekeeping = False

    @contextmanager
    def _own_housekeeping(self) -> Generator[None]:
        # The ledger drops challenges itself (superseded, expired, consumed). Only a cancel the
        # USE CASE asked for is news, so the ledger's own are kept out of the journal.
        self._housekeeping = True
        try:
            yield
        finally:
            self._housekeeping = False

    def issue(self, binding: ChallengeBinding, prompt: str) -> Challenge:
        self._journal.append("issue")
        with self._own_housekeeping():
            return super().issue(binding, prompt)

    def retry(
        self, challenge_id: ChallengeId, client_id: ClientId, tool: EntryPoint, digest: ArgsDigest
    ) -> Challenge:
        self._journal.append("retry")
        with self._own_housekeeping():
            return super().retry(challenge_id, client_id, tool, digest)

    async def wait_for_evidence(self, challenge_id: ChallengeId, timeout_s: float) -> bool:
        self._journal.append("wait")
        with self._telemetry.span(SpanName.CHALLENGE_WAIT):
            return await super().wait_for_evidence(challenge_id, timeout_s)

    def consume(self, challenge_id: ChallengeId) -> ConfirmedChallenge:
        self._journal.append("consume")
        with self._own_housekeeping():
            return super().consume(challenge_id)

    def cancel(self, challenge_id: ChallengeId) -> None:
        if not self._housekeeping:
            self._journal.append("cancel")
        super().cancel(challenge_id)


class JournalingAudit(InMemoryAuditSink):
    """Notes every write as `audit:<kind>` or `audit:<kind>/<event>`, failed ones included.

    Like the real trail it logs `audit.write.failed` when it fails, and it can be made slow, to
    show that the use case does not wait for ever.

    Attributes:
        failing_kinds: Kinds whose writes fail, while the others still succeed.
        delay_s: How long a write takes on the injected clock.
    """

    def __init__(self, clock: Clock, journal: Journal, telemetry: Telemetry) -> None:
        super().__init__()
        self._clock = clock
        self._journal = journal
        self._telemetry = telemetry
        self.failing_kinds: set[AuditKind] = set()
        self.delay_s = 0.0

    async def record(self, record: AuditRecord) -> None:
        event = f"/{record.event.value}" if record.event else ""
        self._journal.append(f"audit:{record.kind.value}{event}")
        if self.delay_s:
            await self._clock.sleep(self.delay_s)
        if self.failing or record.kind in self.failing_kinds:
            self._telemetry.event(
                LogEvent.AUDIT_WRITE_FAILED, kind=record.kind, error_type="AuditWriteError"
            )
            raise AuditWriteError("the journaling audit sink was told to fail")
        await super().record(record)
