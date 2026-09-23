"""`node_hello`: the contract range and the heartbeat. The answer's four fields: tests/e2e."""

from __future__ import annotations

from haso_house.domain import EntryPoint, EnvelopeStatus, NodeManifest, ReasonCode, say_for
from haso_house.ports import LogEvent, LogLevel, MetricName
from tests.usecases_reads_node.rig import KITCHEN, as_kitchen, build_node_rig

HELLO = as_kitchen(EntryPoint.NODE_HELLO)
CURRENT = NodeManifest("voice-node", "0.1.0", contract_min=1, contract_max=1)
FROM_THE_FUTURE = NodeManifest("voice-node", "9.0.0", contract_min=2, contract_max=3)


async def test_a_range_that_only_partly_overlaps_is_still_compatible() -> None:
    rig = build_node_rig()

    envelope = await rig.announcements.hello(HELLO, NodeManifest("voice-node", "0.2.0", 1, 5))

    assert envelope.status is EnvelopeStatus.OK


async def test_a_disjoint_contract_range_is_refused_and_told_nothing() -> None:
    rig = build_node_rig()

    envelope = await rig.announcements.hello(HELLO, FROM_THE_FUTURE)

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CONTRACT_UNSUPPORTED,
    )
    assert envelope.detail is None, "no outbox for a node that cannot read an envelope"
    assert envelope.say == say_for(ReasonCode.CONTRACT_UNSUPPORTED)
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_every_admitted_hello_is_a_heartbeat_in_the_log_and_in_the_metrics() -> None:
    rig = build_node_rig()

    await rig.announcements.hello(HELLO, CURRENT)
    await rig.announcements.hello(HELLO, CURRENT)
    await rig.announcements.hello(HELLO, FROM_THE_FUTURE)

    hellos = rig.telemetry.events_named(LogEvent.NODE_HELLO)
    assert [event.level for event in hellos] == [LogLevel.INFO] * 3
    assert dict(hellos[0].fields) == {
        "node_name": "voice-node",
        "node_version": "0.1.0",
        "contract_min": 1,
        "contract_max": 1,
        "compatible": True,
    }
    assert dict(hellos[2].fields) == {
        "node_name": "voice-node",
        "node_version": "9.0.0",
        "contract_min": 2,
        "contract_max": 3,
        "compatible": False,
    }
    total = rig.telemetry.total
    assert total(MetricName.NODE_HELLOS, client_id=KITCHEN, compatible=True) == 2
    assert total(MetricName.NODE_HELLOS, client_id=KITCHEN, compatible=False) == 1
    assert total(MetricName.NODE_HELLOS) == 3
