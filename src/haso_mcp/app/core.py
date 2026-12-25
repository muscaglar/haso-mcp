"""The security core: the objects every decision and every call to the house goes through.

They are built together, here and nowhere else, because security depends on what they share:

- one `ApprovalSeal`, whose only minter goes to the policy engine, so nothing else can approve;
- one NEVER list and one list of audited targets, checked by the engine AND again by `VoiceHa`;
- one `HouseModel`, so that a decision and its execution look at the same house.
"""

from __future__ import annotations

from dataclasses import dataclass

from haso_house import ha
from haso_house.challenges import ChallengeBook
from haso_house.domain import ApprovalSeal, AuditedTargets, NeverRules, PolicyDocument
from haso_house.executor import Executor
from haso_house.house_model import HouseModel
from haso_house.keys import KeyRegistry
from haso_house.policy import PolicyEngine
from haso_house.ports import AuditSink, Clock, HaLink, IdSource, Telemetry
from haso_house.resolver import TargetResolver
from haso_house.witness import EntityEdgeWitness, WitnessWatcher


@dataclass(frozen=True, slots=True)
class SecurityCore:
    """The house model, the resolver, the policy engine and everything that acts on a decision."""

    model: HouseModel
    """The server's mirror of the house: entities, areas and states."""
    resolver: TargetResolver
    """Turns what a request names into concrete entities."""
    engine: PolicyEngine
    """Decides on resolved entities. The only holder of the approval minter."""
    voice_ha: ha.VoiceHa
    """The only facade that can change the house. It checks the NEVER list again by itself."""
    executor: Executor
    """Runs an approved decision, one service call per entity."""
    book: ChallengeBook
    """The open confirmations, each usable once."""
    feed: ha.WitnessHa
    """What the witness watcher and the announcement pull subscribe to. It only watches."""
    watcher: WitnessWatcher
    """Offers what the server itself observed (a button press) to the open confirmations."""

    @classmethod
    def build(
        cls,
        link: HaLink,
        policy: PolicyDocument,
        registry: KeyRegistry,
        audit: AuditSink,
        clock: Clock,
        ids: IdSource,
        telemetry: Telemetry,
    ) -> SecurityCore:
        """Build the core around the one connection to Home Assistant."""
        never = NeverRules.with_additions(policy.never)
        audited = AuditedTargets.of(policy)
        seal = ApprovalSeal()
        model = HouseModel(link, clock, telemetry)
        engine = PolicyEngine(policy, never, audited, seal.claim_minter(), clock, telemetry)
        voice_ha = ha.VoiceHa(link, model, never, audited, telemetry, clock=clock)
        book = ChallengeBook(clock, ids, telemetry, ttl_s=policy.challenge_ttl_s)
        # The watcher gets the book as an inbox: it can only offer evidence, never approve.
        feed = ha.WitnessHa(link)
        watcher = WitnessWatcher(
            feed, [EntityEdgeWitness(feed, telemetry)], book, registry, model, telemetry
        )
        return cls(
            model=model,
            resolver=TargetResolver(clock, telemetry, routines=policy.routines),
            engine=engine,
            voice_ha=voice_ha,
            executor=Executor(voice_ha, seal, audit, clock, telemetry),
            book=book,
            feed=feed,
            watcher=watcher,
        )
