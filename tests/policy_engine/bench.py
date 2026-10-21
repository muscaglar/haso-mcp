"""The policy engine on a bench: Elm Cottage, a fake clock, recording telemetry, and builders.

Everything is arranged from the shared doubles in `haso_house.testing`. A test furnishes the house
with the few extra entities it needs (`Bench.build(extra=...)`, a Home Assistant group with
`light_group`), proposes on the bench's snapshot and reads the decision through `approved`, `asked`
or `refused`, which fail with the decision itself in the message when the engine answered
something else.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from haso_house.domain import (
    ActionKind,
    ApprovalSeal,
    Approved,
    AuditedTargets,
    ChallengeId,
    Client,
    ClientId,
    ConfirmationProof,
    Decision,
    DecisionId,
    Entity,
    EntityAction,
    EntityId,
    EntityRef,
    EntityState,
    EntryPoint,
    EventOrigin,
    Evidence,
    EvidenceKind,
    HouseSnapshot,
    LightLook,
    NeedsConfirmation,
    NeverRules,
    PolicyDocument,
    ProposedAction,
    ProposedWork,
    Refused,
    RoutineId,
    RoutineRun,
    SessionId,
    SoftConfirmation,
    TurnClaims,
)
from haso_house.policy import PolicyEngine
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_BUTTON,
    Elm,
    FakeClock,
    RecordingTelemetry,
    actuation_ref,
    approval_authority,
    clean_claims,
    elm_policy,
    elm_snapshot,
    make_entity,
)

REF = actuation_ref()
KITCHEN_LIGHTS = (
    Elm.kitchen_ceiling,
    EntityId("light.kitchen_counter"),
    EntityId("light.kitchen_table"),
)


def light_group(object_id: str, *members: str, area: str = "kitchen") -> tuple[Entity, EntityState]:
    """A Home Assistant light group and the state that lists its members, as the mirror holds it."""
    entity = make_entity(f"light.{object_id}", area=area, platform="group")
    listed = {"entity_id": list(members)}  # where Home Assistant lists a group's members
    return entity, EntityState(entity.entity_id, "on", ELM_EPOCH, ELM_EPOCH, listed)


def lit_light(
    object_id: str, *modes: str, area: str = "kitchen", labels: tuple[str, ...] = ()
) -> tuple[Entity, EntityState]:
    """A light Elm Cottage does not have, off, with the colour modes Home Assistant reports."""
    entity = make_entity(f"light.{object_id}", area=area, platform="hue", labels=labels)
    attributes = {"supported_color_modes": list(modes)}
    return entity, EntityState(entity.entity_id, "off", ELM_EPOCH, ELM_EPOCH, attributes)


def more_kitchen_lights(count: int) -> tuple[Entity, ...]:
    """Lights Elm Cottage does not have, so that the kitchen can cross the 6 and 12 limits."""
    return tuple(
        make_entity(f"light.kitchen_spot_{number}", area="kitchen", platform="hue")
        for number in range(1, count + 1)
    )


@dataclass(frozen=True, slots=True)
class Bench:
    """One engine with its doubles, and the snapshot every proposal of the test is made on."""

    engine: PolicyEngine
    clock: FakeClock
    telemetry: RecordingTelemetry
    snapshot: HouseSnapshot
    seal: ApprovalSeal

    @classmethod
    def build(
        cls,
        document: PolicyDocument | None = None,
        *,
        extra: Iterable[Entity] = (),
        groups: Iterable[tuple[Entity, EntityState]] = (),
        without: Iterable[EntityId] = (),
        audited: AuditedTargets | None = None,
        clock: FakeClock | None = None,
        telemetry: RecordingTelemetry | None = None,
    ) -> Bench:
        """Furnish Elm Cottage with `extra` and `groups`, take `without` away, wire an engine.

        `groups` are entities with the state the mirror holds for them: a group's lists its
        members, a light's its colour modes (`lit_light`).
        """
        clock, telemetry = clock or FakeClock(), telemetry or RecordingTelemetry()
        grouped = list(groups)
        policy = elm_policy() if document is None else document
        seal, minter = approval_authority()
        engine = PolicyEngine(
            policy,
            NeverRules.with_additions(policy.never),
            AuditedTargets.of(policy) if audited is None else audited,
            minter,
            clock,
            telemetry,
        )
        house = elm_snapshot(clock)
        gone = set(without)
        kept = [entity for entity in house.entities.values() if entity.entity_id not in gone]
        snapshot = HouseSnapshot.build(
            entities=[*kept, *extra, *(entity for entity, _ in grouped)],
            areas=house.areas.values(),
            states=[*house.states.values(), *(state for _, state in grouped)],
            synced_at=house.synced_at,
            connection_id=house.connection_id,
        )
        return cls(engine, clock, telemetry, snapshot, seal)

    def entities(self, *entity_ids: str) -> tuple[Entity, ...]:
        """The snapshot's entities with these ids, in the order given."""
        return tuple(self.snapshot.entities[EntityId(entity_id)] for entity_id in entity_ids)

    def act(
        self,
        kind: ActionKind,
        *entity_ids: str,
        value: float | str | None = None,
        unit: str | None = None,
        named: bool = False,
    ) -> EntityAction:
        """What `act` proposes on this house. `named` means the caller wrote the ids out itself."""
        given = frozenset(EntityId(entity_id) for entity_id in entity_ids)
        ids = given if named else frozenset[EntityId]()
        return EntityAction(kind, self.entities(*entity_ids), value, unit, named_ids=ids)

    def light(self, *entity_ids: str, look: LightLook | None = None) -> EntityAction:
        """What `act` proposes for `set_light` with `look` on these lights, described."""
        return EntityAction(ActionKind.SET_LIGHT, self.entities(*entity_ids), look=look)

    def evaluate(
        self, proposal: ProposedAction, proof: ConfirmationProof | None = None
    ) -> Decision:
        """Put a proposal to the engine on the bench's snapshot."""
        return self.engine.evaluate(proposal, REF, self.snapshot, proof)


def propose(
    client: Client,
    work: ProposedWork,
    *,
    tool: EntryPoint | None = None,
    claims: TurnClaims | None = None,
    session_tainted: bool = False,
) -> ProposedAction:
    """A proposal of a clean, attended turn, through the tool that normally carries such work."""
    usual = EntryPoint.RUN_ROUTINE if isinstance(work, RoutineRun) else EntryPoint.ACT
    return ProposedAction(
        decision_id=DecisionId("decision-1"),
        client=client,
        tool=usual if tool is None else tool,
        claims=clean_claims() if claims is None else claims,
        session_tainted=session_tainted,
        work=work,
    )


def routine(routine_id: str) -> RoutineRun:
    """What `run_routine` proposes."""
    return RoutineRun(RoutineId(routine_id))


def unattended(*, media_playing: bool = False, wake_word: bool = False) -> TurnClaims:
    """The claims of a clean session whose turn had no wake word (or has media playing)."""
    return TurnClaims(
        session_id=SessionId("session-1"),
        wake_word=wake_word,
        tainted=False,
        sources=(),
        transcript="",
        media_playing=media_playing,
    )


def button_press(
    client_id: str = "kitchen-node",
    *,
    witness: EntityRef = KITCHEN_BUTTON,
    origin: EventOrigin = EventOrigin.LOCAL,
    observed_at: datetime = ELM_EPOCH,
) -> Evidence:
    """Evidence as the witness module would hand it on: the kitchen node's button, just now."""
    return Evidence(
        kind=EvidenceKind.ENTITY_EDGE,
        client_id=ClientId(client_id),
        witness=witness,
        entity_id=Elm.kitchen_button,
        observed_at=observed_at,
        origin=origin,
    )


def soft_yes(accepted_at: datetime = ELM_EPOCH) -> SoftConfirmation:
    """The client's own yes, as the challenge ledger stamps it: just now."""
    return SoftConfirmation(ChallengeId("challenge-1"), accepted_at)


def approved(decision: Decision) -> Approved:
    """The decision, which must be an approval."""
    assert isinstance(decision, Approved), decision
    return decision


def asked(decision: Decision) -> NeedsConfirmation:
    """The decision, which must ask for a confirmation."""
    assert isinstance(decision, NeedsConfirmation), decision
    return decision


def refused(decision: Decision) -> Refused:
    """The decision, which must be a refusal."""
    assert isinstance(decision, Refused), decision
    return decision
