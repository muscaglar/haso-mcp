"""What an operator sees of a request: one span tree, and nothing personal in any of it.

`RecordingTelemetry` already refuses a field of the wrong TYPE. These tests look at the VALUES
a whole scenario left behind, because a token-typed field could still be handed an entity id.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from enum import Enum

from haso_house.domain import Recognition, RecognitionSource
from haso_house.ports import SpanName
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    Elm,
    FakeHouse,
    RecordingTelemetry,
)
from tests.e2e.harness import OPERATOR, Cottage, act, open_cottage, turn

TRANSCRIPT = "open the lounge blind and turn on the big light please"
SENTENCE = "switch the big kitchen light on would you"
ROUTINE = "We're off to bed!"  # a phrase of the goodnight routine, said whole
ANNOUNCEMENT = "The washing machine has finished."


def _teach_the_sentence(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence(SENTENCE, heard)


def _lineage(telemetry: RecordingTelemetry, name: SpanName) -> list[str]:
    """The names from the root span down to the last span called `name`."""
    span, names = telemetry.spans_named(name)[-1], list[str]()
    while span is not None:
        names.insert(0, span.name.value)
        span = span.parent
    return names


def _everything_said(telemetry: RecordingTelemetry) -> Iterator[str]:
    """Every field, attribute, context and label value of a scenario, as text."""
    for event in telemetry.events:
        yield from map(_text, [*event.fields.values(), *event.context.values()])
    for span in telemetry.spans:
        yield from map(_text, [*span.attributes.values(), *span.context.values()])
    for metric in telemetry.metrics:
        yield from metric.labels.values()


def _text(value: object) -> str:
    return str(value.value) if isinstance(value, Enum) else str(value)


async def test_one_act_is_one_span_tree_from_the_http_request_to_each_service_call(
    cottage: Cottage,
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", domain="light"))  # three lights

    # `ha.request` would hang below `executor.call`: the real link emits it, the fake does not.
    assert _lineage(cottage.telemetry, SpanName.EXECUTOR_CALL) == [
        "http.request",
        "tool.call",
        "executor.execute",
        "executor.call",
    ]
    for stage in (SpanName.RESOLVER_RESOLVE, SpanName.POLICY_EVALUATE):
        assert _lineage(cottage.telemetry, stage) == ["http.request", "tool.call", stage.value]
    # The run is the executor's OWN task and still nests: one call span for each light, under it.
    (execute,) = cottage.telemetry.spans_named(SpanName.EXECUTOR_EXECUTE)
    calls = cottage.telemetry.spans_named(SpanName.EXECUTOR_CALL)
    assert [call.parent for call in calls] == [execute] * 3
    assert all(span.finished and span.error_type is None for span in cottage.telemetry.spans)


async def _a_day_at_the_cottage(cottage: Cottage) -> set[str]:
    """Act, confirm, be refused, speak a sentence and a routine, search, explain and announce:
    every entry point that is handed a person's words or a secret. Returns the secrets only this
    run knows."""
    spoken = turn(transcript=TRANSCRIPT)
    blind = act("open", key="turn-2", ids=[Elm.lounge_blind])  # every call has a key of its own
    sentence = {"text": SENTENCE, "idempotency_key": "turn-3"}
    bedtime = {"text": ROUTINE, "idempotency_key": "turn-4"}
    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", domain="light"), claims=spoken)
    first = await cottage.call(KITCHEN_NODE_KEY, "act", blind, claims=spoken)
    await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, blind, first.state, Elm.kitchen_button, claims=spoken
    )
    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=["lock.front_door"]))
    said = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", sentence, claims=spoken)
    ran = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", bedtime, claims=spoken)
    found = await cottage.call(KITCHEN_NODE_KEY, "find", {"query": "ceiling"}, claims=spoken)
    explained = await cottage.call(
        LAPTOP_KEY,
        "policy_explain",
        {"client": "kitchen-node", "utterance": SENTENCE},
        mount=OPERATOR,
    )
    assert [said.outcome, ran.outcome, found.outcome, explained.outcome] == [("ok", None)] * 4
    await cottage.say(ANNOUNCEMENT)
    outbox_uri = await cottage.outbox_uri(KITCHEN_NODE_KEY)
    await cottage.read(KITCHEN_NODE_KEY, outbox_uri)
    assert first.state is not None
    return {outbox_uri.rsplit("/", 1)[1], first.state}


async def test_no_field_attribute_or_label_of_a_whole_scenario_holds_anything_personal() -> None:
    async with open_cottage(_teach_the_sentence) as cottage:
        personal = await _a_day_at_the_cottage(cottage)
        registries = cottage.house.registries()
        said = list(_everything_said(cottage.telemetry))

    personal |= {TRANSCRIPT, SENTENCE, ROUTINE, ANNOUNCEMENT}
    personal |= {KITCHEN_NODE_KEY, hashlib.sha256(KITCHEN_NODE_KEY.encode()).hexdigest()}
    personal |= {str(entity.entity_id) for entity in registries.entities}
    personal |= {entity.name for entity in registries.entities}
    personal |= {area.name for area in registries.areas}

    assert len(said) > 100  # the scenario was observed at all
    leaked = {(secret, value) for value in said for secret in personal if secret in value}
    assert not leaked
