"""Dry run and undo, seen from a client: what WOULD happen, and "no, undo that".

Every scenario checks the HOUSE as well as the answer. A dry run must leave it alone; an undo
must put back exactly what the caller's last action changed, and nothing policy would not allow.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditKind,
    CallService,
    EntityId,
    LabelId,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import HaRequestFailedError, LogEvent
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
)
from tests.e2e.harness import LONG_POLL_S, Cottage, act, open_cottage, turn

COUNTER = EntityId("light.kitchen_counter")
TABLE = EntityId("light.kitchen_table")
KITCHEN_LIGHTS = [Elm.kitchen_ceiling, COUNTER, TABLE]
SENTENCE = "switch the big kitchen light on would you"
CEILING_ON = act("turn_on", ids=[Elm.kitchen_ceiling])
OPEN_BLIND = act("open", key="blind-1", ids=[Elm.lounge_blind])


def undo(key: str = "undo-1") -> dict[str, Any]:
    return {"idempotency_key": key}


def dry(arguments: dict[str, Any]) -> dict[str, Any]:
    return arguments | {"dry_run": True}


def brightness(cottage: Cottage, light: EntityId) -> object:
    state = cottage.house.state_of(light)
    assert state is not None
    return state.attributes.get("brightness")


# ------------------------------------------------------------------------------------ dry run


async def test_a_dry_run_says_what_would_change_and_leaves_the_house_the_cache_and_undo_alone(
    cottage: Cottage,
) -> None:
    lights_on = act("turn_on", domain="light")

    would = await cottage.call(KITCHEN_NODE_KEY, "act", dry(lights_on))

    assert would.outcome == ("ok", None)
    assert "say" not in would.envelope  # a dry run is silent
    assert would.detail == {
        "dry_run": True,
        "services": ["light.turn_on"],
        "would_change": sorted(KITCHEN_LIGHTS),
    }
    assert [cottage.state_of(light) for light in KITCHEN_LIGHTS] == ["off"] * 3
    assert cottage.link.service_calls == ()
    of_the_call = [record for record in cottage.audit.records if record.request_id is not None]
    assert [(record.kind, record.dry_run) for record in of_the_call] == [
        (AuditKind.DECISION, True),  # decided and on the trail, and no EXECUTION follows
        (AuditKind.TOOL_CALL, True),  # a replay never reads as a live call, a miss included
    ]
    (finished,) = cottage.telemetry.events_named(LogEvent.TOOL_CALL_FINISHED)
    assert finished.fields["dry_run"] is True
    # Nothing to undo, and nothing in the idempotency cache: the real call, SAME key, runs.
    nothing = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())
    real = await cottage.call(KITCHEN_NODE_KEY, "act", lights_on)
    assert nothing.outcome == ("refused", "nothing_to_undo")
    assert (real.outcome, real.detail["replayed"]) == (("ok", None), False)
    assert [cottage.state_of(light) for light in KITCHEN_LIGHTS] == ["on"] * 3


LOUNGE_LIGHTS = act("turn_on", area="lounge", domain="light")


@pytest.mark.parametrize(
    ("arguments", "claims", "need", "named", "count"),
    [
        # Behind the witness button a real call says HOW MANY and names nothing, so a dry run
        # does the same: only ids the caller wrote out itself come back.
        (LOUNGE_LIGHTS, turn(), "witness", [], 3),
        (OPEN_BLIND, turn(), "witness", [Elm.lounge_blind], 1),
        # What the key could change alone, a real call names in `changed`.
        (
            act("turn_on", domain="light"),
            turn(wake_word=False),
            "soft",
            sorted(KITCHEN_LIGHTS),
            None,
        ),
    ],
    ids=["witness-described", "witness-named", "soft"],
)
async def test_a_dry_run_names_the_confirmation_a_real_call_would_need_and_opens_none(
    cottage: Cottage,
    arguments: dict[str, Any],
    claims: dict[str, Any],
    need: str,
    named: list[str],
    count: int | None,
) -> None:
    would = await cottage.call(KITCHEN_NODE_KEY, "act", dry(arguments), claims=claims)

    assert would.outcome == ("ok", None)
    assert would.detail["would_need"] == need
    assert (would.detail["would_change"], would.detail.get("count")) == (named, count)
    assert would.state is None  # no round was opened: there is nothing to retry
    assert cottage.records(AuditKind.CHALLENGE) == []
    assert cottage.link.service_calls == ()


async def test_replaying_many_sessions_as_dry_runs_leaves_the_live_sessions_alone(
    cottage: Cottage,
) -> None:
    # The taint mirror holds 64 sessions a client, and pushing a TAINTED one out distrusts every
    # new session of that client for an hour. A dry run reads the mirror and never writes it.
    for number in range(70):
        claims = turn(f"replayed-{number}", tainted=number == 0)
        would = await cottage.call(KITCHEN_NODE_KEY, "act", dry(CEILING_ON), claims=claims)
        assert would.outcome[1] == ("tainted_session" if number == 0 else None)
        await cottage.clock.advance(2.5)  # a replay pays the rate limit like any other call

    live = await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON, claims=turn("live-session"))

    assert live.outcome == ("ok", None)
    assert cottage.telemetry.events_named(LogEvent.TAINT_RAISED) == []


async def test_a_dry_run_is_refused_as_the_real_call_would_be_and_is_no_oracle(
    cottage: Cottage,
) -> None:
    async def would(arguments: dict[str, Any], **claims: Any) -> dict[str, Any]:
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", dry(arguments), claims=turn(**claims))
        return answer.envelope

    never = await would(act("turn_on", ids=["lock.front_door"]))
    tainted = await would(CEILING_ON, tainted=True)
    not_yours = await would(act("turn_on", ids=["light.bedroom_lamp"]))
    not_there = await would(act("turn_on", ids=["light.no_such_lamp"]))

    assert never == {
        "contract": 1,
        "status": "refused",
        "reason": "never_tier",
        "detail": {"blocked": ["lock.front_door"], "dry_run": True},
    }
    assert (tainted["status"], tainted["reason"]) == ("refused", "tainted_session")
    assert not_yours == not_there  # out of scope still looks exactly like absent
    assert (not_there["status"], not_there["reason"]) == ("miss", "no_match")
    assert cottage.link.service_calls == ()


def _teach_the_sentence(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence(SENTENCE, heard)


async def test_a_routine_and_a_sentence_can_be_dry_run_too() -> None:
    async with open_cottage(_teach_the_sentence) as cottage:
        routine = await cottage.call(
            KITCHEN_NODE_KEY, "run_routine", dry({"routine": "goodnight", "idempotency_key": "r"})
        )
        sentence = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", dry({"text": SENTENCE, "idempotency_key": "s"})
        )

        # A routine's script is not the caller's to know, in a dry run either.
        assert routine.detail == {
            "dry_run": True,
            "routine": "goodnight",
            "services": ["script.turn_on"],
        }
        assert "say" not in routine.envelope
        assert sentence.detail == {
            "dry_run": True,
            "intent": "HassTurnOn",
            "services": ["light.turn_on"],
            "would_change": [Elm.kitchen_ceiling],
        }
        assert cottage.link.service_calls == ()


# --------------------------------------------------------------------------------------- undo


async def test_on_then_undo_is_off_again_and_the_trail_links_the_two(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"

    undone = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert undone.outcome == ("ok", None)
    assert undone.envelope["say"] == "Undone."
    assert undone.detail == {"changed": [Elm.kitchen_ceiling], "failed": [], "replayed": False}
    assert cottage.state_of(Elm.kitchen_ceiling) == "off"
    acted, decided = cottage.records(AuditKind.DECISION)
    (_, executed) = cottage.records(AuditKind.EXECUTION)
    assert acted.undo_of is None
    assert decided.undo_of == executed.undo_of == acted.decision_id  # an ordinary pair, linked
    assert (decided.tool, executed.services) == ("undo", ("light.turn_off",))


async def test_what_a_spoken_sentence_did_can_be_undone_too() -> None:
    async with open_cottage(_teach_the_sentence) as cottage:
        said = {"text": SENTENCE, "idempotency_key": "turn-1"}
        assert (await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said)).outcome[0] == "ok"
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"

        undone = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

        assert undone.outcome == ("ok", None)
        assert cottage.state_of(Elm.kitchen_ceiling) == "off"


async def test_only_the_last_action_is_undone_and_only_once(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "turn-2", ids=[COUNTER]))

    first = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("undo-1"))
    repeated = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("undo-1"))  # a lost answer
    again = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("undo-2"))  # undoing the undo

    assert (first.outcome, repeated.outcome) == (("ok", None), ("ok", None))
    assert repeated.detail["replayed"] is True
    assert again.outcome == ("refused", "nothing_to_undo")
    assert again.envelope["say"] == "There is nothing to undo."
    assert (cottage.state_of(Elm.kitchen_ceiling), cottage.state_of(COUNTER)) == ("on", "off")
    assert len(cottage.link.service_calls) == 3  # two actions and ONE undo

    # Once the executor no longer REPLAYS that key, the same key is no way to run it again:
    # somebody has switched the light back on since, and a node's retry queue must not undo that.
    cottage.house.set_state(COUNTER, "on")
    await cottage.clock.advance(61.0)
    stale = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("undo-1"))

    assert stale.outcome == ("refused", "nothing_to_undo")
    assert cottage.state_of(COUNTER) == "on"
    assert len(cottage.link.service_calls) == 3


async def test_two_undos_in_flight_under_two_keys_run_the_inverse_once(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)

    racing = [cottage.begin(cottage.call(KITCHEN_NODE_KEY, "undo", undo(key))) for key in "ab"]
    outcomes = sorted([(await answer).outcome for answer in racing], key=str)

    assert outcomes == [("ok", None), ("refused", "nothing_to_undo")]
    undone = [r for r in cottage.records(AuditKind.EXECUTION) if r.undo_of is not None]
    assert len(undone) == 1 and cottage.state_of(Elm.kitchen_ceiling) == "off"
    assert len(cottage.link.service_calls) == 2  # the action and ONE undo


async def test_an_undo_that_was_refused_has_claimed_nothing_another_key_still_undoes(
    cottage: Cottage,
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    refused = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("a"), claims=turn(tainted=True))
    left_on = cottage.state_of(Elm.kitchen_ceiling)  # a tainted undo is refused like any action

    later = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("b"), claims=turn("kitchen-s2"))

    assert (refused.outcome, left_on) == (("refused", "tainted_session"), "on")
    assert later.outcome == ("ok", None)
    assert cottage.state_of(Elm.kitchen_ceiling) == "off"


async def test_an_undo_home_assistant_refused_has_undone_nothing_and_another_key_may_try(
    cottage: Cottage,
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    cottage.link.fail_next(CallService, HaRequestFailedError("unknown_error"))

    failed = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("a"))
    again = await cottage.call(KITCHEN_NODE_KEY, "undo", undo("b"))

    assert failed.outcome[0] != "ok" and again.outcome == ("ok", None)
    assert cottage.state_of(Elm.kitchen_ceiling) == "off"


async def test_only_what_the_action_really_changed_is_put_back(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)  # the ceiling light was on before

    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "all", domain="light"))
    await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "all", domain="light"))  # replayed
    undone = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert sorted(undone.detail["changed"]) == [COUNTER, TABLE]
    assert [cottage.state_of(light) for light in KITCHEN_LIGHTS] == ["on", "off", "off"]


def _reading(cottage: Cottage, entity_id: EntityId, attribute: str | None) -> object:
    state = cottage.house.state_of(entity_id)
    assert state is not None
    return state.state if attribute is None else state.attributes[attribute]


SPEAKER, THERMOSTAT = Elm.kitchen_speaker, Elm.lounge_thermostat


CEILING = Elm.kitchen_ceiling


@pytest.mark.parametrize(
    ("key", "arguments", "entity_id", "attribute"),
    [
        # Dimmed to 30 first (see below): the undo of 80 puts back 30, not the untouched light.
        (KITCHEN_NODE_KEY, act("set_brightness", value=80, ids=[CEILING]), CEILING, "brightness"),
        (KITCHEN_NODE_KEY, act("set_volume", value=20, ids=[SPEAKER]), SPEAKER, "volume_level"),
        (KITCHEN_NODE_KEY, act("mute", ids=[SPEAKER]), SPEAKER, "is_volume_muted"),
        # A player that cannot mute is muted by its volume, and its volume is put back.
        (
            LOUNGE_NODE_KEY,
            act("mute", ids=[Elm.lounge_speaker]),
            Elm.lounge_speaker,
            "volume_level",
        ),
        (KITCHEN_NODE_KEY, act("media_pause", ids=[SPEAKER]), SPEAKER, None),
        (
            LOUNGE_NODE_KEY,
            act("set_temperature", value=20, ids=[THERMOSTAT]),
            THERMOSTAT,
            "temperature",
        ),
        # The pendant was off: a colour given to it is taken back by switching it off again.
        (
            KITCHEN_NODE_KEY,
            {**act("set_light", ids=[TABLE]), "light": {"color": "red"}},
            TABLE,
            None,
        ),
    ],
    ids=["brightness", "volume", "mute", "mute by volume", "pause", "set-point", "a look"],
)
async def test_every_undoable_kind_is_put_back_to_the_value_it_had_just_before(
    cottage: Cottage,
    key: str,
    arguments: dict[str, Any],
    entity_id: EntityId,
    attribute: str | None,
) -> None:
    cottage.house.set_state(Elm.kitchen_speaker, "playing", is_volume_muted=False)
    await cottage.clock.settle()
    dim = act("set_brightness", "earlier", 30, ids=[CEILING])
    assert (await cottage.call(KITCHEN_NODE_KEY, "act", dim)).outcome == ("ok", None)
    before = _reading(cottage, entity_id, attribute)

    assert (await cottage.call(key, "act", arguments)).outcome == ("ok", None)
    assert _reading(cottage, entity_id, attribute) != before
    undone = await cottage.call(key, "undo", undo())

    assert undone.outcome == ("ok", None)
    assert _reading(cottage, entity_id, attribute) == before


async def test_a_target_that_is_gone_cannot_be_put_back(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    cottage.house.rename(Elm.kitchen_ceiling, EntityId("light.kitchen_pendant"))
    await cottage.clock.advance(1.0)  # the mirror reloads once the registries have been quiet

    refused = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert refused.outcome == ("refused", "not_undoable")
    assert len(cottage.link.service_calls) == 1


@pytest.mark.parametrize(
    ("after_s", "outcome"), [(299, ("ok", None)), (300, ("refused", "nothing_to_undo"))]
)
async def test_an_undo_comes_too_late_after_five_minutes(
    cottage: Cottage, after_s: int, outcome: tuple[str, str | None]
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)

    await cottage.clock.advance(after_s)
    late = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert late.outcome == outcome
    assert cottage.state_of(Elm.kitchen_ceiling) == ("off" if outcome[0] == "ok" else "on")


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_routine", {"routine": "goodnight", "idempotency_key": "turn-1"}),
        ("act", act("turn_on", ids=["scene.kitchen_cooking"])),
        ("act", act("set_brightness", value=80, ids=[Elm.kitchen_ceiling, COUNTER])),
    ],
    ids=["routine", "scene", "different-prior-states"],
)
async def test_what_cannot_be_put_back_is_not_undoable_and_the_answer_says_so(
    cottage: Cottage, tool: str, arguments: dict[str, Any]
) -> None:
    # Two lights at different levels: no SINGLE inverse action puts both back.
    cottage.house.set_state(Elm.kitchen_ceiling, "on", brightness=50)
    cottage.house.set_state(COUNTER, "on", brightness=200)
    await cottage.clock.settle()
    assert (await cottage.call(KITCHEN_NODE_KEY, tool, arguments)).outcome == ("ok", None)
    ran = len(cottage.link.service_calls)

    refused = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert refused.outcome == ("refused", "not_undoable")
    assert refused.envelope["say"] == "I can't undo that."
    assert len(cottage.link.service_calls) == ran


async def test_a_target_that_has_become_never_is_not_put_back(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)
    entities = {entity.entity_id: entity for entity in cottage.house.registries().entities}
    labelled = replace(entities[Elm.kitchen_ceiling], labels=frozenset({LabelId("critical_power")}))
    cottage.house.update_entity(labelled)
    await cottage.clock.advance(1.0)  # the mirror reloads once the registries have been quiet

    refused = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    # Refused by the ENGINE, naming nothing (the caller named nothing). The facade's own NEVER
    # check stands behind it for every approval alike: tests/integration_core/test_stolen_key.py.
    assert refused.outcome == ("refused", "never_tier")
    assert "detail" not in refused.envelope
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"
    assert len(cottage.link.service_calls) == 1


async def test_another_node_cannot_undo_this_nodes_action(cottage: Cottage) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "act", CEILING_ON)

    theirs = await cottage.call(LOUNGE_NODE_KEY, "undo", undo())

    assert theirs.outcome == ("refused", "nothing_to_undo")
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"


async def test_an_undo_confirmed_late_still_means_the_action_it_was_asked_about(
    cottage: Cottage,
) -> None:
    # Another action ran between the two rounds of an undo. The yes was given for "put the
    # light back off"; it must not be spent on putting back what came after.
    async def dim(percent: int) -> None:
        arguments = act("set_brightness", f"dim-{percent}", percent, ids=[Elm.kitchen_ceiling])
        assert (await cottage.call(KITCHEN_NODE_KEY, "act", arguments)).outcome == ("ok", None)

    unattended = turn(wake_word=False)
    await dim(30)
    asked = await cottage.call(KITCHEN_NODE_KEY, "undo", undo(), claims=unattended)
    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    await dim(80)
    at_eighty = brightness(cottage, Elm.kitchen_ceiling)

    late = await cottage.call(
        KITCHEN_NODE_KEY, "undo", undo(), claims=unattended, state=asked.state, confirm=True
    )

    assert late.outcome == ("refused", "challenge_mismatch")
    assert brightness(cottage, Elm.kitchen_ceiling) == at_eighty


async def test_an_undo_that_needs_a_witness_waits_for_one_like_any_other_action(
    cottage: Cottage,
) -> None:
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, OPEN_BLIND, asked.state, Elm.kitchen_button
    )
    assert cottage.state_of(Elm.lounge_blind) == "open"
    cottage.house.release(Elm.kitchen_button)
    await cottage.clock.advance(30.0)  # a button counts again once it has rested in `off`

    first = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())

    assert first.outcome == ("needs_confirmation", "witness_required")
    assert cottage.state_of(Elm.lounge_blind) == "open"  # undo is no way round the witness tier

    final = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, undo(), first.state, Elm.kitchen_button, tool="undo"
    )

    assert final.outcome == ("ok", None)
    assert cottage.state_of(Elm.lounge_blind) == "closed"


async def test_an_undo_held_at_the_button_does_not_undo_what_was_done_while_it_waited(
    cottage: Cottage,
) -> None:
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, OPEN_BLIND, asked.state, Elm.kitchen_button
    )
    cottage.house.release(Elm.kitchen_button)
    await cottage.clock.advance(30.0)
    first = await cottage.call(KITCHEN_NODE_KEY, "undo", undo())
    held = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "undo", undo(), state=first.state))
    await cottage.clock.settle()

    # While somebody walks to the button, somebody else asks for the light. The press was for
    # "close the blind again"; the LAST action is now the light, which nobody asked to undo.
    light = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "meanwhile", ids=[CEILING]))
    await cottage.press(Elm.kitchen_button)
    late = await cottage.finish(held, after_s=LONG_POLL_S)

    assert light.outcome == ("ok", None)
    assert late.outcome == ("refused", "nothing_to_undo")
    assert (cottage.state_of(Elm.lounge_blind), cottage.state_of(CEILING)) == ("open", "on")
    assert len(cottage.link.service_calls) == 2  # the blind and the light; no inverse of either
