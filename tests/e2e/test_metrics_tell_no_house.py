"""`/metrics` takes no key, so whoever has a node's shell can read it before and after a call.

What the house holds out of a key's reach is answered to it exactly like what the house does not
hold. The page has to say the same of the two, or it answers what the envelope withheld: which
entities there are, and which of them are locks.
"""

from __future__ import annotations

from collections import Counter

import pytest

from haso_house.domain import EntityId, Recognition, RecognitionSource
from haso_house.ports import METRICS, MetricKind
from haso_house.testing import LOUNGE_NODE_KEY, FakeHouse, make_entity
from tests.e2e.harness import Answer, Cottage, act, open_cottage, turn

TWINS = {
    "a light": ("light.kitchen_ceiling", "light.kitchen_nothing"),
    "a lock": ("lock.front_door", "lock.back_door"),
    "a scene": ("scene.study_reading", "scene.study_nothing"),
    "a script": ("script.goodnight", "script.nothing"),
    "a member of a group": ("light.study_all", "light.study_nothing"),
}


def a_study(house: FakeHouse) -> None:
    """A scene of the study, and a light group in it with a member behind a NEVER switch."""
    plug = make_entity("switch.study_rack", area="study", labels=("critical_power",))
    house.add_entity(plug, "on")
    group = make_entity("light.study_all", area="study", platform="group")
    house.add_entity(group, "on", entity_id=[plug.entity_id])
    scene = make_entity("scene.study_reading", area="study", platform="homeassistant")
    house.add_entity(scene, "unknown", entity_id=[group.entity_id])


def counted(cottage: Cottage) -> Counter[str]:
    """How often each series was written so far; how LONG something took is no fact of the house."""
    return Counter(
        f"{recorded.metric} {dict(recorded.labels)}"
        for recorded in cottage.telemetry.metrics
        if METRICS[recorded.metric].kind is not MetricKind.GAUGE
    )


@pytest.mark.parametrize("dry_run", [False, True], ids=["for real", "as a dry run"])
@pytest.mark.parametrize("kind", TWINS)
async def test_the_page_counts_a_thing_out_of_reach_like_a_thing_that_is_not_there(
    kind: str, dry_run: bool
) -> None:
    real, made_up = TWINS[kind]
    async with open_cottage(a_study) as cottage:
        written: list[Counter[str]] = []
        answers: list[Answer] = []
        for n, name in enumerate((real, made_up)):
            before = counted(cottage)
            asked = act("turn_on", f"turn-{n}", ids=[name]) | {"dry_run": dry_run}
            answers.append(await cottage.call(LOUNGE_NODE_KEY, "act", asked))
            written.append(counted(cottage) - before)

        there, nowhere = answers
        assert there.outcome == nowhere.outcome == ("miss", "no_match")
        assert written[0] == written[1]
        assert written[0], "the call itself is counted"


SPOKEN = {
    "turn on the kitchen ceiling": ("HassTurnOn", "light.kitchen_ceiling"),
    "is the front door locked": ("HassGetState", "lock.front_door"),
    "lock the front door": ("HassTurnOn", "lock.front_door"),
}
"""What Home Assistant makes of a sentence about a thing it has. It knows no key's reach."""


@pytest.mark.parametrize("sentence", SPOKEN)
async def test_the_page_counts_a_sentence_about_a_thing_out_of_reach_like_any_other_miss(
    sentence: str,
) -> None:
    def teach(house: FakeHouse) -> None:
        intent, entity_id = SPOKEN[sentence]
        heard = Recognition(RecognitionSource.BUILTIN, intent, {}, (EntityId(entity_id),))
        house.script_sentence(sentence, heard)

    async with open_cottage(teach) as cottage:
        written: list[Counter[str]] = []
        for n, text in enumerate((sentence, "turn on the kitchen nothing")):
            before = counted(cottage)
            asked = {"text": text, "idempotency_key": f"turn-{n}"}
            answer = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", asked)
            assert answer.outcome == ("miss", "not_recognised")
            written.append(counted(cottage) - before)

        assert written[0] == written[1]


async def test_the_page_counts_a_script_nobody_declared_like_one_that_is_not_there() -> None:
    # `run_routine` with the id of a script that the house has and policy.yaml does not name.
    async with open_cottage(a_study) as cottage:
        script = make_entity("script.panic", platform="script")
        cottage.house.add_entity(script, "off")
        written: list[Counter[str]] = []
        for n, name in enumerate(("panic", "nothing")):
            before = counted(cottage)
            asked = {"routine": name, "idempotency_key": f"turn-{n}", "turn": turn()}
            await cottage.call(LOUNGE_NODE_KEY, "run_routine", asked)
            written.append(counted(cottage) - before)

        assert written[0] == written[1]
