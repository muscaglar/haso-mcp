"""When something fails half way through an action: what is written down, and what a retry does.

The other files of this directory put stubs behind the servers. Here the REAL core stands behind
the real adapter (the container of tests/e2e/harness.py, Home Assistant being the only double),
because the question is the hand-over: a voice node that gets a failure retries the same call
under the same idempotency key, and a light that was switched must not be switched again.
"""

from __future__ import annotations

import pytest

from haso_house.domain import AuditKind, CallService, EntityId
from haso_house.ports import LogEvent
from haso_house.testing import KITCHEN_NODE_KEY, Elm
from haso_house.usecases import UndoMemory
from haso_mcp.auth import CRASH_TEXT
from tests.e2e.harness import Cottage, act, open_cottage

LIGHTS = [Elm.kitchen_ceiling, EntityId("light.kitchen_counter"), EntityId("light.kitchen_table")]
LIGHTS_ON = act("turn_on", "turn-7", ids=LIGHTS)
SECRET = "zz4711zz"


def _service_calls(cottage: Cottage) -> int:
    """How often Home Assistant was asked to do something, failed attempts included."""
    return sum(isinstance(request, CallService) for request in cottage.link.asked)


async def test_an_odd_failure_on_one_light_is_a_partial_answer_and_a_retry_reruns_nothing() -> None:
    async with open_cottage() as cottage:
        before = {light: cottage.state_of(light) for light in LIGHTS}
        cottage.link.fail_next(CallService, RuntimeError(f"the hub said {SECRET}"))

        first = await cottage.call(KITCHEN_NODE_KEY, "act", LIGHTS_ON)
        retry = await cottage.call(KITCHEN_NODE_KEY, "act", LIGHTS_ON)

        states = {light: cottage.state_of(light) for light in LIGHTS}
        decisions = cottage.records(AuditKind.DECISION)
        executions = cottage.records(AuditKind.EXECUTION)
        calls = cottage.records(AuditKind.TOOL_CALL)

    # No mapped error, and still one light's failure and not a crash: the person hears what
    # was done and that the rest failed.
    assert first.result["isError"] is False
    assert first.outcome == ("partial", "some_calls_failed")
    (failed,) = first.detail["failed"]
    assert sorted([*first.detail["changed"], failed]) == sorted(LIGHTS)
    assert first.detail["replayed"] is False
    assert before == dict.fromkeys(LIGHTS, "off")
    assert states == {light: "off" if light == failed else "on" for light in LIGHTS}
    # Everything is on the trail: ONE decision and what ran, and both calls. The retry was put
    # to nobody again, so it left no record but its own, which says that it was a replay.
    assert len(decisions) == 1 and len(executions) == 1 and len(calls) == 2
    assert [record.replayed for record in calls] == [None, True]
    assert {record.request_id for record in executions} <= {record.request_id for record in calls}
    # The retry is answered from the first run: the two lights that went on are not switched
    # again, and the one that failed is not quietly tried a second time either.
    assert retry.outcome == first.outcome
    assert retry.detail == {**first.detail, "replayed": True}
    assert _service_calls(cottage) == 3
    written = first.body + retry.body + repr((cottage.telemetry, cottage.audit.records)).encode()
    assert SECRET.encode() not in written


async def test_a_bug_after_the_lights_went_on_is_on_the_trail_and_a_retry_repeats_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The fault is injected where it hurts most: the house HAS changed and the answer is lost.
    def a_bug(*_: object, **__: object) -> None:
        raise RuntimeError(f"a bug that mentions {SECRET}")

    async with open_cottage() as cottage:
        with monkeypatch.context() as patched:
            patched.setattr(UndoMemory, "after_run", a_bug)
            crashed = await cottage.call(KITCHEN_NODE_KEY, "act", LIGHTS_ON)
        retry = await cottage.call(KITCHEN_NODE_KEY, "act", LIGHTS_ON)

        states = [cottage.state_of(light) for light in LIGHTS]
        executions = cottage.records(AuditKind.EXECUTION)
        (reported,) = cottage.telemetry.events_named(LogEvent.TOOL_CALL_CRASHED)

    assert crashed.result["isError"] is True
    assert [block["text"] for block in crashed.result["content"]] == [CRASH_TEXT]
    assert reported.fields["error_type"] == "RuntimeError"
    assert states == ["on", "on", "on"]
    # What was done is written down although the call crashed ...
    assert len(cottage.records(AuditKind.DECISION)) == 2
    (execution,) = executions
    assert sorted(execution.entity_ids) == sorted(LIGHTS)
    # ... so the node's retry is a replay with a defined answer, not a second run or crash.
    assert retry.result["isError"] is False
    assert retry.outcome == ("ok", None)
    assert (sorted(retry.detail["changed"]), retry.detail["replayed"]) == (sorted(LIGHTS), True)
    assert _service_calls(cottage) == 3
    assert SECRET.encode() not in crashed.body + repr(cottage.telemetry).encode()
