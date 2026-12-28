"""When somebody says yes, says no or presses the button is when somebody is at home.

`/metrics` answers anyone on the machine, so nothing on the page may tell a confirmation from the
calls beside it: not a question, not its answer, not the press.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable

import pytest

from haso_house.domain import AuditKind
from haso_house.ports import METRICS, MetricKind, MetricName
from haso_house.testing import KITCHEN_NODE_KEY, Elm
from tests.e2e.harness import Answer, Cottage, act, open_cottage, turn

LIGHT = act("turn_on", ids=[Elm.kitchen_ceiling])
BLIND = act("open", ids=[Elm.lounge_blind])
UNATTENDED = turn(wake_word=False)
"""Nobody said the wake word: the kitchen's own light is asked about."""

TELLING = ("confirm", "challenge", "declined", "expired", "witness")


def written(cottage: Cottage) -> Counter[str]:
    """How often each series of a call was written. How long it took is `_seconds`' own."""
    return Counter(
        f"{recorded.metric} {sorted(recorded.labels.items())}"
        for recorded in cottage.telemetry.metrics
        if METRICS[recorded.metric].kind is not MetricKind.GAUGE
    )


def telling(cottage: Cottage) -> list[str]:
    """The series with a label value that names a confirmation."""
    return [
        f"{recorded.metric} {name}={value}"
        for recorded in cottage.telemetry.metrics
        for name, value in recorded.labels.items()
        if any(word in value for word in TELLING)
    ]


async def _light(cottage: Cottage, state: str | None = None, answer: bool | None = None) -> Answer:
    return await cottage.call(
        KITCHEN_NODE_KEY, "act", LIGHT, claims=UNATTENDED, state=state, confirm=answer
    )


async def _yes(cottage: Cottage) -> None:
    asked = await _light(cottage)
    done = await _light(cottage, asked.state, answer=True)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    assert done.outcome == ("ok", None)


async def _no(cottage: Cottage) -> None:
    asked = await _light(cottage)
    left = await _light(cottage, asked.state, answer=False)
    assert left.outcome == ("refused", "confirmation_declined")


async def _too_late(cottage: Cottage) -> None:
    asked = await _light(cottage)
    await cottage.clock.advance(100)
    late = await _light(cottage, asked.state, answer=True)
    assert late.outcome == ("refused", "challenge_expired")


async def _press(cottage: Cottage) -> None:
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", BLIND)
    done = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, BLIND, asked.state, Elm.kitchen_button
    )
    assert asked.outcome == ("needs_confirmation", "witness_required")
    assert done.outcome == ("ok", None)


@pytest.mark.parametrize("ending", [_yes, _no, _too_late, _press])
async def test_no_label_on_the_page_tells_of_a_question_or_of_its_answer(
    ending: Callable[[Cottage], Awaitable[None]],
) -> None:
    async with open_cottage() as cottage:
        await ending(cottage)

        assert telling(cottage) == []
        assert cottage.audit.of_kind(AuditKind.CHALLENGE), "the trail has it all, as before"


async def test_a_question_and_a_yes_are_counted_like_two_calls_that_were_not_asked_about() -> None:
    async with open_cottage() as cottage:
        await _yes(cottage)
        asked = written(cottage)
    async with open_cottage() as cottage:
        for key in ("turn-1", "turn-2"):
            await cottage.call(
                KITCHEN_NODE_KEY, "act", act("turn_on", key, ids=[Elm.kitchen_ceiling])
            )
        plain = written(cottage)

    # The one difference is that a question sends nothing to the house, as a dry run sends nothing.
    assert set(asked) == set(plain)
    decided = [series for series in asked if series.startswith(MetricName.POLICY_DECISIONS.value)]
    assert [(asked[series], plain[series]) for series in decided] == [(2, 2)]
