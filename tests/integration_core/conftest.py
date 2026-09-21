"""The core graph of Elm Cottage, wired by hand as the composition root will wire it.

This is where the REAL engine, resolver, mirror, facades, executor, challenge book and witness
meet for the first time, with no use case and no protocol in front of them. Only the outside
world is a double: Home Assistant (`FakeHaLink` over the in-memory house), the clock, the ids,
the audit sink, the client directory and telemetry.

The wiring is the part under test, so it is spelled out in `_wire` and follows the security
design: ONE `NeverRules` and ONE `AuditedTargets` go to both the engine and `VoiceHa`, the
executor gets the seal and the engine the seal's only minter, and the watcher sees the challenge
book as an inbox and nothing more.

One thing differs from Elm Cottage as it ships: here the lounge node has a confirm button too
(`lounge_node_with_a_button`). Elm's lounge node has no pin, and a press of a button that is
nobody's pin is dropped before any rule is asked. With two pinned clients a press in the wrong
room is real evidence, for the wrong client, and the layers that bind evidence to a client have
something to refuse.

Every test gets a fresh graph with the mirror synced and the witness watcher running. When the
test is over, the fixture fails it if a background service stopped on its own, or if `VoiceHa`'s
re-check fired: on a legitimate path the two layers never disagree.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass, replace

import pytest

from haso_house.challenges import ChallengeBook
from haso_house.domain.actions import ActionKind, ActRequest, RoutineRequest, TargetSelector
from haso_house.domain.approved import ActuationRef, ApprovalMinter, ApprovedAction
from haso_house.domain.challenges import Challenge, ChallengeBinding, ConfirmationKind
from haso_house.domain.client_keys import ClientsDocument
from haso_house.domain.clients import Client
from haso_house.domain.decisions import (
    Decision,
    EntityAction,
    NeedsConfirmation,
    ProposedAction,
    RoutineRun,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.execution import ExecutionReport
from haso_house.domain.ids import DecisionId, EntityId, IdempotencyKey, RequestId, RoutineId
from haso_house.domain.never import NeverRules
from haso_house.domain.policy_rules import AuditedTargets, PolicyDocument
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.executor import Executor
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ha.witness_ha import WitnessHa
from haso_house.house_model import HouseModel
from haso_house.policy.engine import PolicyEngine
from haso_house.ports.telemetry_labels import PolicyLayer
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.resolver import TargetResolver
from haso_house.testing.builders import approval_authority, clean_claims
from haso_house.testing.elm_cottage import (
    LOUNGE_BUTTON,
    elm_clients,
    elm_cottage,
    elm_policy,
    lounge_node,
)
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.fake_ids import SequentialIdSource
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_clients import StaticClientDirectory
from haso_house.witness import EntityEdgeWitness, WitnessWatcher

_PATIENCE = 8
"""How often `Core.promptly` lets the event loop settle before it gives up."""

_LONGEST_RUN_S = 20.0
"""Longer than any run of the executor can last (its own limits add up to 17 s)."""


@dataclass(slots=True)
class Core:
    """The wired graph, with the doubles a test pokes and reads.

    Attributes:
        minter: The engine's own minter. Kept ONLY so that one test can go round the engine on
            purpose and show that the facade stops what results.
        facade_block_expected: That one test sets it; every other test fails on a facade block.
    """

    clock: FakeClock
    ids: SequentialIdSource
    telemetry: RecordingTelemetry
    house: FakeHouse
    link: FakeHaLink
    audit: InMemoryAuditSink
    policy: PolicyDocument
    model: HouseModel
    resolver: TargetResolver
    engine: PolicyEngine
    executor: Executor
    book: ChallengeBook
    watcher: WitnessWatcher
    minter: ApprovalMinter
    facade_block_expected: bool = False

    def snapshot(self) -> HouseSnapshot:
        """The mirror's current picture of the house."""
        return self.model.snapshot()

    def state(self, entity_id: EntityId) -> str:
        """The state Home Assistant itself (the in-memory house) holds for an entity."""
        state = self.house.state_of(entity_id)
        assert state is not None, f"Elm Cottage has no {entity_id}"
        return state.state

    def act(
        self, kind: ActionKind, targets: TargetSelector, value: float | str | None = None
    ) -> ActRequest:
        """An `act` request with an idempotency key of its own, as a node's harness sends it."""
        return ActRequest(kind, targets, IdempotencyKey(self.ids.new_id()), value)

    def routine(self, routine_id: str) -> RoutineRequest:
        """A `run_routine` request with an idempotency key of its own."""
        return RoutineRequest(RoutineId(routine_id), IdempotencyKey(self.ids.new_id()))

    def decide(
        self,
        client: Client,
        request: ActRequest | RoutineRequest,
        proof: ConfirmationProof | None = None,
    ) -> Decision:
        """Resolve and evaluate on ONE fresh snapshot: request, proposed action, decision.

        The turn is clean and began with a wake word, so the answer shows the tier and nothing
        incidental. A second call with the proof of a consumed challenge is the re-evaluation.
        """
        snapshot = self.model.snapshot()
        if isinstance(request, ActRequest):
            targets = request.targets
            found = self.resolver.resolve(targets, client, snapshot)
            named = frozenset(targets.entity_ids)
            work = EntityAction(request.kind, found.entities, request.value, request.unit, named)
            tool = EntryPoint.ACT
        else:
            work, tool = RoutineRun(request.routine), EntryPoint.RUN_ROUTINE
        proposal = ProposedAction(
            DecisionId(self.ids.new_id()), client, tool, clean_claims(), False, work
        )
        ref = ActuationRef(RequestId(self.ids.new_id()), request.idempotency_key, request.digest)
        return self.engine.evaluate(proposal, ref, snapshot, proof)

    def open_challenge(self, client: Client, request: ActRequest) -> Challenge:
        """Ask, be told that a WITNESS is needed, and open the challenge bound to that decision."""
        asked = self.decide(client, request)
        assert isinstance(asked, NeedsConfirmation), asked
        assert asked.kind is ConfirmationKind.WITNESS
        binding = ChallengeBinding(
            client.client_id,
            EntryPoint.ACT,
            request.digest,
            asked.kind,
            tuple(sorted(set(asked.entity_ids))),
            asked.policy_hash,
        )
        return self.book.issue(binding, asked.prompt)

    async def execute(self, action: ApprovedAction) -> ExecutionReport:
        """Hand an approval to the real executor; a run that hangs fails the test."""
        return await self.promptly(self.executor.execute(action))

    async def promptly[ResultT](self, work: Awaitable[ResultT]) -> ResultT:
        """Await work that needs NO virtual time to pass; fail the test instead of hanging.

        The in-memory house answers at once, so an execution or a woken long-poll is over within
        a few turns of the event loop. One that is not is waiting on a clock nobody advances.
        """
        task = asyncio.ensure_future(work)
        for _ in range(_PATIENCE):
            if task.done():
                return task.result()
            await self.clock.settle()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("still waiting, on a clock that nobody advances")

    def facade_blocks(self) -> float:
        """The value of `haso_never_blocks_total{layer="facade"}`."""
        return self.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE)


def lounge_node_with_a_button() -> Client:
    """Elm's lounge node, pinned to the lounge's own confirm button (see the module docstring)."""
    return replace(lounge_node(), witness_pin=LOUNGE_BUTTON)


def _clients() -> ClientsDocument:
    """Elm's clients.yaml, with the lounge node's entry swapped for the one that has a button."""
    elm, lounge = elm_clients(), lounge_node_with_a_button()
    entries = tuple(
        replace(entry, client=lounge) if entry.client.client_id == lounge.client_id else entry
        for entry in elm.entries
    )
    return replace(elm, entries=entries)


def _wire() -> Core:
    clock, ids, telemetry = FakeClock(), SequentialIdSource(), RecordingTelemetry()
    house = elm_cottage(clock)
    link = FakeHaLink(house, clock)
    audit = InMemoryAuditSink()
    policy = elm_policy()
    never = NeverRules.with_additions(policy.never)
    audited = AuditedTargets.of(policy)
    seal, minter = approval_authority()

    model = HouseModel(link, clock, telemetry)
    engine = PolicyEngine(policy, never, audited, minter, clock, telemetry)
    voice = VoiceHa(link, model, never, audited, telemetry, clock=clock)
    executor = Executor(voice, seal, audit, clock, telemetry)
    book = ChallengeBook(clock, ids, telemetry, ttl_s=policy.challenge_ttl_s)
    feed = WitnessHa(link)
    watcher = WitnessWatcher(
        feed,
        [EntityEdgeWitness(feed, telemetry)],
        book,
        StaticClientDirectory(_clients(), clock),
        model,
        telemetry,
    )
    return Core(
        clock=clock,
        ids=ids,
        telemetry=telemetry,
        house=house,
        link=link,
        audit=audit,
        policy=policy,
        model=model,
        resolver=TargetResolver(clock, telemetry),
        engine=engine,
        executor=executor,
        book=book,
        watcher=watcher,
        minter=minter,
    )


@pytest.fixture
async def core() -> AsyncIterator[Core]:
    graph = _wire()
    services = [asyncio.create_task(graph.model.run()), asyncio.create_task(graph.watcher.run())]
    await graph.clock.settle()
    assert graph.model.is_synced, "the mirror did not load Elm Cottage"
    yield graph
    await graph.clock.settle()
    stopped = [service for service in services if service.done()]  # `run` only ends by crashing
    closing = asyncio.ensure_future(graph.executor.aclose())
    await graph.clock.advance(_LONGEST_RUN_S)  # a run a failed test left behind meets its limits
    await graph.promptly(closing)
    for service in services:
        service.cancel()
    await asyncio.gather(*services, return_exceptions=True)
    assert not stopped, f"a background service stopped on its own: {stopped}"
    if not graph.facade_block_expected:
        assert graph.facade_blocks() == 0, "ha.voice.blocked fired on a legitimate path"
