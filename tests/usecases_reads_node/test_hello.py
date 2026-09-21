"""`node_hello`: the contract range, the caller's own outbox, the policy serial, the heartbeat."""

from __future__ import annotations

import pytest

from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.node import NodeManifest
from haso_house.domain.phrases import say_for
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import call_context
from haso_house.testing.elm_cottage import lounge_node
from tests.usecases_reads_node.rig import (
    KITCHEN,
    LOUNGE,
    as_kitchen,
    build_node_rig,
    everything_emitted,
)

HELLO = as_kitchen(EntryPoint.NODE_HELLO)
CURRENT = NodeManifest("voice-node", "0.1.0", contract_min=1, contract_max=1)
FROM_THE_FUTURE = NodeManifest("voice-node", "9.0.0", contract_min=2, contract_max=3)


async def test_an_overlapping_contract_range_is_answered_with_the_four_facts() -> None:
    rig = build_node_rig()

    envelope = await rig.hello.hello(HELLO, CURRENT)

    assert envelope.to_wire() == {
        "contract": 1,
        "status": "ok",
        "detail": {
            "contract_min": 1,
            "contract_max": 1,
            "outbox_uri": rig.queue.uri_for(KITCHEN),
            "policy_serial": 7,
        },
    }


async def test_a_range_that_only_partly_overlaps_is_still_compatible() -> None:
    rig = build_node_rig()

    envelope = await rig.hello.hello(HELLO, NodeManifest("voice-node", "0.2.0", 1, 5))

    assert envelope.status is EnvelopeStatus.OK


async def test_a_disjoint_contract_range_is_refused_and_told_nothing() -> None:
    rig = build_node_rig()

    envelope = await rig.hello.hello(HELLO, FROM_THE_FUTURE)

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.REFUSED,
        ReasonCode.CONTRACT_UNSUPPORTED,
    )
    assert envelope.detail is None, "no outbox for a node that cannot read an envelope"
    assert envelope.say == say_for(ReasonCode.CONTRACT_UNSUPPORTED)
    assert [done.envelope for done in rig.guard.concluded] == [envelope]


async def test_the_outbox_and_the_serial_are_the_callers_and_the_policys() -> None:
    rig = build_node_rig()
    rig.policy.serial = 12

    envelope = await rig.hello.hello(call_context(lounge_node(), EntryPoint.NODE_HELLO), CURRENT)

    assert envelope.detail is not None
    assert envelope.detail["outbox_uri"] == rig.queue.uri_for(LOUNGE)
    assert envelope.detail["outbox_uri"] != rig.queue.uri_for(KITCHEN)
    assert envelope.detail["policy_serial"] == 12


async def test_every_admitted_hello_is_a_heartbeat_in_the_log_and_in_the_metrics() -> None:
    rig = build_node_rig()

    await rig.hello.hello(HELLO, CURRENT)
    await rig.hello.hello(HELLO, CURRENT)
    await rig.hello.hello(HELLO, FROM_THE_FUTURE)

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


async def test_the_outbox_uri_is_in_the_answer_and_nowhere_in_the_telemetry() -> None:
    rig = build_node_rig()

    envelope = await rig.hello.hello(HELLO, CURRENT)

    assert envelope.detail is not None
    uri = str(envelope.detail["outbox_uri"])
    emitted = everything_emitted(rig.telemetry)
    assert uri not in emitted
    assert uri.rsplit("/", 1)[1] not in emitted, "the token alone is as good as the URI"
    assert "house://" not in emitted


@pytest.mark.parametrize(
    "reason", [ReasonCode.SCOPE_MISSING, ReasonCode.CLIENT_SUSPENDED, ReasonCode.RATE_LIMITED]
)
async def test_a_refused_admission_is_concluded_and_is_no_heartbeat(reason: ReasonCode) -> None:
    rig = build_node_rig()
    rig.guard.refusal = ToolEnvelope.because(reason)

    envelope = await rig.hello.hello(HELLO, CURRENT)

    assert envelope == rig.guard.refusal
    assert [done.envelope for done in rig.guard.concluded] == [envelope]
    assert rig.telemetry.events == []
    assert rig.telemetry.metrics == []


async def test_a_hello_is_admitted_charged_and_concluded_as_node_hello() -> None:
    rig = build_node_rig()

    envelope = await rig.hello.hello(as_kitchen(EntryPoint.ACT), CURRENT)

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [
        (EntryPoint.NODE_HELLO, True)
    ]
    (done,) = rig.guard.concluded
    assert (done.ctx.tool, done.envelope, done.text) == (EntryPoint.NODE_HELLO, envelope, None)
