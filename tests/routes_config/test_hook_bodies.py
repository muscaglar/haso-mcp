"""What the hook makes of a body: a draft for the use case, or `invalid_arguments`.

An unusable body never reaches the use case, so the hook itself admits it (it costs a rate-limit
token) and concludes it (it is audited) before answering 400. How the body is WAITED for is in
`test_hook_body_reading.py`.
"""

from __future__ import annotations

import json

import pytest

from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.outbox import (
    MAX_ANNOUNCEMENT_LENGTH,
    MAX_ANNOUNCEMENT_TTL_S,
    OutboxPriority,
)
from haso_house.domain.reasons import ReasonCode
from haso_mcp.routes import MAX_TARGET_LENGTH, parse_announcement
from tests.routes_config.hook_harness import WASHING_DONE, HookHarness

INVALID = ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS)
MARKER = "zx-marker-what-the-automation-sent"


def _body(**changes: object) -> bytes:
    return json.dumps({**WASHING_DONE, **changes}).encode()


UNUSABLE = {
    "malformed-json": b"{this is not json",
    "empty": b"",
    "not-utf8": b'{"target": "kitchen-node", "text": "\xff\xfe"}',
    "a-list": b'["kitchen-node", "Dinner is ready."]',
    "a-string": b'"Dinner is ready."',
    "nested-too-deep": b"[" * 60_000,
    "no-target": b'{"text": "Dinner is ready."}',
    "no-text": b'{"target": "kitchen-node"}',
    "empty-target": _body(target=""),
    "target-not-text": _body(target=7),
    "target-longer-than-an-id": _body(target="n" * (MAX_TARGET_LENGTH + 1)),
    "target-lone-surrogate": b'{"target": "kitchen-\\ud800", "text": "Dinner is ready."}',
    "text-not-text": _body(text=["Dinner", "is", "ready."]),
    "blank-text": _body(text="   "),
    "text-lone-surrogate-escaped": b'{"target": "kitchen-node", "text": "Dinner \\udc00"}',
    "text-lone-surrogate-bytes": b'{"target": "kitchen-node", "text": "Dinner \xed\xa0\x80"}',
    "text-over-300": _body(text="x" * (MAX_ANNOUNCEMENT_LENGTH + 1)),
    "ttl-over-3600": _body(ttl_s=MAX_ANNOUNCEMENT_TTL_S + 1),
    "ttl-zero": _body(ttl_s=0),
    "ttl-negative": _body(ttl_s=-5),
    "ttl-text": _body(ttl_s="300"),
    "ttl-flag": _body(ttl_s=True),
    "ttl-null": _body(ttl_s=None),
    "ttl-not-a-number": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": NaN}',
    "ttl-infinite": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": Infinity}',
    "ttl-absurd": b'{"target": "kitchen-node", "text": "Hi.", "ttl_s": ' + b"9" * 400 + b"}",
    "priority-unknown": _body(priority="urgent"),
    "priority-not-text": _body(priority=["high"]),
    "priority-null": _body(priority=None),
    "unknown-field": _body(ttl=60),
}


@pytest.mark.parametrize("raw", UNUSABLE.values(), ids=UNUSABLE.keys())
async def test_an_unusable_body_is_400_after_being_admitted_and_concluded(
    harness: HookHarness, raw: bytes
) -> None:
    response = await harness.post(raw=raw)

    assert response.status_code == 400
    assert ToolEnvelope.from_wire(response.json()) == INVALID
    assert harness.announce.calls == []
    ((admitted, charged),) = harness.guard.admitted
    assert charged is True
    assert admitted.tool is EntryPoint.HOOK_ANNOUNCE
    assert admitted.client.client_id == "house-automations"
    (conclusion,) = harness.guard.concluded
    assert conclusion.ctx is admitted
    assert conclusion.envelope == INVALID
    assert conclusion.text is None


async def test_an_unusable_body_from_an_empty_bucket_is_429_not_400(harness: HookHarness) -> None:
    limited = ToolEnvelope.because(ReasonCode.RATE_LIMITED, detail={"retry_after_s": 4.5})
    harness.guard.refusal = limited

    response = await harness.post(raw=b"{this is not json")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "5"
    assert ToolEnvelope.from_wire(response.json()) == limited
    assert [conclusion.envelope for conclusion in harness.guard.concluded] == [limited]


async def test_a_usable_body_is_left_to_the_use_case_to_admit_and_conclude(
    harness: HookHarness,
) -> None:
    response = await harness.post()

    assert response.status_code == 202
    assert len(harness.announce.calls) == 1
    assert harness.guard.admitted == []
    assert harness.guard.concluded == []


async def test_absent_options_take_the_documented_defaults(harness: HookHarness) -> None:
    await harness.post(WASHING_DONE)

    ((_, draft),) = harness.announce.calls
    assert draft.target == "kitchen-node"
    assert draft.text == "The washing machine has finished."
    assert draft.priority is OutboxPriority.NORMAL
    assert draft.ttl_s == 300.0


async def test_the_limits_themselves_are_accepted(harness: HookHarness) -> None:
    longest = "x" * MAX_ANNOUNCEMENT_LENGTH
    longest_id = "n" * MAX_TARGET_LENGTH

    response = await harness.post(
        {"target": longest_id, "text": longest, "priority": "high", "ttl_s": 3600}
    )

    assert response.status_code == 202
    ((_, draft),) = harness.announce.calls
    assert draft.target == longest_id
    assert draft.text == longest
    assert draft.priority is OutboxPriority.HIGH
    assert draft.ttl_s == MAX_ANNOUNCEMENT_TTL_S


async def test_the_refusal_never_repeats_what_was_sent(harness: HookHarness) -> None:
    response = await harness.post({"target": MARKER, "text": MARKER, "priority": MARKER})

    assert response.status_code == 400
    assert MARKER not in response.text
    assert MARKER not in repr(harness.guard.concluded)


async def test_text_outside_ascii_is_ordinary_text(harness: HookHarness) -> None:
    words = "Der Kuchen ist fertig \N{BIRTHDAY CAKE}"

    response = await harness.post({"target": "kitchen-node", "text": words})

    assert response.status_code == 202
    assert harness.announce.calls[0][1].text == words


def test_every_draft_the_parser_lets_through_can_be_written_to_a_nodes_outbox() -> None:
    # `json` decodes a lone surrogate without complaint; nothing downstream can encode one.
    assert parse_announcement(b'{"target": "kitchen-node", "text": "\\ud83c\\udf82"}') is not None
    assert parse_announcement(b'{"target": "kitchen-node", "text": "\\ud83c"}') is None


def test_parse_announcement_answers_none_for_a_body_that_never_came() -> None:
    assert parse_announcement(None) is None
