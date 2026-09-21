"""The EXECUTION record the executor writes itself: who changed what, under which decision."""

from __future__ import annotations

from datetime import timedelta

from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import EvidenceKind, SoftConfirmation
from haso_house.domain.ids import ChallengeId
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import approved_action
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from tests.executor.rig import (
    ATTIC,
    KITCHEN_LIGHTS,
    StubCaller,
    bench,
    lights_on,
    report_of,
    witnessed,
)

CEILING, COUNTER, _ = KITCHEN_LIGHTS


async def test_an_execution_record_says_who_changed_what_under_which_decision() -> None:
    rig = bench()
    action = approved_action(
        rig.minter,
        lights_on(CEILING, ATTIC, COUNTER),
        request_id="request-41",
        decision_id="decision-17",
    )

    report = await rig.executor.execute(action)

    assert rig.audit.records == [
        AuditRecord(
            at=report.finished_at,
            kind=AuditKind.EXECUTION,
            request_id=action.ref.request_id,
            client_id=action.client_id,
            tool=EntryPoint.ACT,
            decision_id=action.decision_id,
            tier=Tier.KEY_ALONE,
            entity_ids=(CEILING, COUNTER),
            failed_ids=(ATTIC,),
            services=("light.turn_on",),
            policy_hash=action.policy_hash,
        )
    ]


async def test_the_record_of_a_witnessed_action_names_the_evidence() -> None:
    rig = bench()

    await rig.executor.execute(witnessed(rig.minter, CEILING))

    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.tier is Tier.WITNESS
    assert record.evidence_kind is EvidenceKind.ENTITY_EDGE
    assert record.evidence_entity == Elm.kitchen_button
    assert record.challenge_id is None


async def test_the_record_of_a_softly_confirmed_action_names_the_challenge() -> None:
    rig = bench()
    yes = SoftConfirmation(ChallengeId("challenge-7"), ELM_EPOCH)

    await rig.executor.execute(approved_action(rig.minter, lights_on(CEILING), proof=yes))

    (record,) = rig.audit.of_kind(AuditKind.EXECUTION)
    assert record.challenge_id == "challenge-7"
    assert record.evidence_kind is None
    assert record.evidence_entity is None


async def test_the_record_is_stamped_when_the_last_call_ended() -> None:
    clock = FakeClock()
    rig = bench(StubCaller(clock, every_call_takes=2.0), clock=clock)
    running = await rig.running(approved_action(rig.minter, lights_on(CEILING)))

    await clock.advance(2)

    report = report_of(running)
    assert report.finished_at == ELM_EPOCH + timedelta(seconds=2)
    assert [record.at for record in rig.audit.records] == [report.finished_at]
