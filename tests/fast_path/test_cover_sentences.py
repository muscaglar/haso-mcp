"""Cover sentences, from the frame Home Assistant answers to the plan a person expects.

Home Assistant's own sentences answer "open the lounge blind" with `HassTurnOn` and a `cover`
domain slot; `HassOpenCover` and `HassCloseCover` are its older names for the same thing. Both
are planned. The frames below are written after the recogniser's reply shape, NOT recorded from
a real Home Assistant: UNVERIFIED until one such reply is saved here, its names and entity ids
rewritten to Elm Cottage's.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import ActionKind, EntityId, RecogniseSentence
from haso_house.ha.commands import decode
from haso_house.testing import Elm
from tests.fast_path.rig import build_rig, entity_ids, planned

GARAGE_NOTE = "policy still decides: the NEVER list and the WITNESS tier are not the planner's"


def _reply(intent: str, domain: str, *matched: EntityId) -> list[dict[str, Any]]:
    """What `conversation/agent/homeassistant/debug` answers for one fully matched sentence."""
    verdict = {
        "intent": {"name": intent},
        "slots": {"name": "lounge blind", "domain": domain},
        "details": {
            "name": {"name": "name", "value": "Lounge Blind", "text": "lounge blind"},
            "domain": {"name": "domain", "value": domain, "text": ""},
        },
        "targets": {entity_id: {"matched": True} for entity_id in matched},
        "match": True,
        "source": "builtin",
    }
    return [{"results": [verdict]}]


@pytest.mark.parametrize(
    ("said", "intent", "kind"),
    [
        ("open the lounge blind", "HassTurnOn", ActionKind.OPEN),
        ("close the lounge blind", "HassTurnOff", ActionKind.CLOSE),
        ("open the lounge blind", "HassOpenCover", ActionKind.OPEN),
        ("close the lounge blind", "HassCloseCover", ActionKind.CLOSE),
    ],
)
async def test_a_cover_sentence_is_planned_under_the_current_and_the_older_intent_name(
    said: str, intent: str, kind: ActionKind
) -> None:
    rig = build_rig()
    recognition = decode(
        RecogniseSentence(said, "en-GB"), _reply(intent, "cover", Elm.lounge_blind)
    )
    rig.teach(said, recognition)

    plan = planned(await rig.plan(said))

    assert (plan.kind, entity_ids(plan)) == (kind, [Elm.lounge_blind]), GARAGE_NOTE
    assert plan.intent == intent
    assert (plan.value, plan.unit) == (None, None)
