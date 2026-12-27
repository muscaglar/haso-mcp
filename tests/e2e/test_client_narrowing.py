"""One client asked first, one client with its own routines, through the REAL server.

docs/CONTRACTS.md section 7. The heart of it is one claim: a routine outside a client's list is
answered as one that does not exist. It is proved by TWINS. Two cottages get the same requests:
in one the routine is declared and the lounge node's list leaves it out, in the other nobody ever
declared it. Every answer is the same, byte for byte, on every path that can reach a routine.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AuditKind,
    Client,
    ClientConfirm,
    ClientsDocument,
    EntryPoint,
    PolicyDocument,
    ReasonCode,
    Recognition,
    RecognitionSource,
    Routine,
    RoutineId,
    Scope,
)
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
)
from tests.e2e.harness import (
    OPERATOR,
    Answer,
    Cottage,
    act,
    edited_clients,
    open_cottage,
    turn,
)
from tests.e2e.test_agent_scenes import lounge_as_left, save
from tests.e2e.test_spoken_routines import ran, said, scripts_run
from tests.e2e.test_vocabulary import LOUNGE_HEARS, VOCABULARY, lines_of

GOODNIGHT, WELCOME = RoutineId("goodnight"), RoutineId("welcome_home")
NO_ROUTINE = frozenset[RoutineId]()
UNKNOWN = ("refused", "unknown_routine")
ASKED = ("needs_confirmation", "soft_confirmation_required")

EARLY_NIGHT = RoutineId("early_night")
ITS_SCRIPT = make_entity(
    "script.early_night", area="lounge", platform="script", unique_id="elm-early-night"
)
"""A routine whose script stands in the lounge: the lounge node may read what is in that room."""
NOBODYS_SCRIPT = make_entity("script.lounge_fan", area="lounge", platform="script")
"""One that no routine runs. It is read like any other thing of the room, and never acted on."""
ALMOST_ITS_NAME = replace(
    make_entity("light.early_nights", area="lounge", platform="hue"), name="Early Nights"
)
"""A lamp that "early night" finds, by its singular, only where nothing has that very name."""


def lounge_with(**changed: Any) -> ClientsDocument:
    """Elm Cottage's clients.yaml, with `changed` on the lounge node's entry."""
    return edited_clients("lounge-node", client_entry(changed_node(**changed), LOUNGE_NODE_KEY))


def changed_node(**changed: Any) -> Client:
    return replace(lounge_node(), **changed)


# ------------------------------------------------------------------------------------------------
# A routine outside the list, and one nobody declared: twins.
# ------------------------------------------------------------------------------------------------


def with_early_night() -> PolicyDocument:
    policy = elm_policy()
    phrases = ("i am going up",)
    routine = Routine(EARLY_NIGHT, ITS_SCRIPT.ref, "Sleep well.", True, phrases=phrases)
    return replace(policy, routines=(*policy.routines, routine))


IN_THE_HOUSES_WORDS = "run the early night script"
"""A sentence Home Assistant takes for the script itself, and no phrase of the routine."""


IN_WORDS_FOR_BOTH = "turn on early night"
"""One that Home Assistant takes for the script and for the lounge lamp."""


def _a_lit_lounge(house: FakeHouse) -> None:
    lounge_as_left(house)
    house.add_entity(NOBODYS_SCRIPT)
    house.add_entity(ALMOST_ITS_NAME, "off")
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.lounge_lamp,))
    house.script_sentence(IN_WORDS_FOR_BOTH, heard)


def _its_script_and_a_lit_lounge(house: FakeHouse) -> None:
    _a_lit_lounge(house)
    house.add_entity(ITS_SCRIPT)
    both = (ITS_SCRIPT.entity_id, Elm.lounge_lamp)
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=both)
    house.script_sentence(IN_WORDS_FOR_BOTH, heard)
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(ITS_SCRIPT.entity_id,))
    house.script_sentence(IN_THE_HOUSES_WORDS, heard)


def _run(**more: Any) -> dict[str, Any]:
    return {"routine": EARLY_NIGHT, "idempotency_key": "turn-1", **more}


async def _confirmed(cottage: Cottage) -> list[Answer]:
    """A yes nobody asked for, with a state no server sealed."""
    return [
        await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", _run(), state="v1.never-sealed", confirm=True
        )
    ]


async def _after_a_lamp(cottage: Cottage) -> list[Answer]:
    """`undo` after a refused routine still means the action before it."""
    return [
        await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_off", "a", ids=[Elm.lounge_lamp])),
        await cottage.call(LOUNGE_NODE_KEY, "run_routine", _run()),
        await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "b"}),
        await cottage.call(LOUNGE_NODE_KEY, "undo", {"idempotency_key": "c"}),
    ]


async def _a_scene_of_its_name(cottage: Cottage) -> list[Answer]:
    """Kept before the owner declared the routine: still listed, run by name, and said."""
    _, saved = await save(cottage, "date night")
    (kept,) = cottage.scene_store.scenes
    await cottage.scene_store.delete(kept.scene_id)
    await cottage.scene_store.save(replace(kept, name="early night"), most=1)
    await cottage.clock.advance(5.0)  # the scenes file is read again
    listed = await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {})
    run = {"scene": "early night", "idempotency_key": "a"}
    return [
        saved,
        listed,
        await cottage.call(LOUNGE_NODE_KEY, "run_scene", run),
        await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("Early night!", "b")),
    ]


async def _with_no_trail(cottage: Cottage) -> list[Answer]:
    cottage.audit.failing = True
    return [
        await cottage.call(LOUNGE_NODE_KEY, "run_routine", _run()),
        await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("early night", "b")),
    ]


def _one(tool: str, arguments: dict[str, Any], **how: Any) -> Callable[[Cottage], Any]:
    async def ask(cottage: Cottage) -> list[Answer]:
        return [await cottage.call(LOUNGE_NODE_KEY, tool, arguments, **how)]

    return ask


async def _lists(cottage: Cottage) -> list[Answer]:
    return [
        await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {}),
        await cottage.read(LOUNGE_NODE_KEY, VOCABULARY),
        await cottage.read(LOUNGE_NODE_KEY, "house://map/self"),
    ]


PATHS: dict[str, Callable[[Cottage], Awaitable[list[Answer]]]] = {
    "run_routine": _one("run_routine", _run()),
    "a dry run": _one("run_routine", _run(dry_run=True)),
    "a tainted session": _one("run_routine", _run(), claims=turn(tainted=True)),
    "no wake word, over media": _one(
        "run_routine", _run(), claims=turn(wake_word=False, media_playing=True)
    ),
    "a yes nobody asked for": _confirmed,
    "a trail that cannot be written": _with_no_trail,
    "its id, said": _one("handle_utterance", said("Early night.")),
    "its phrase, said": _one("handle_utterance", said("I am going up!")),
    "its phrase, in a tainted session": _one(
        "handle_utterance", said("I am going up!"), claims=turn(tainted=True, wake_word=False)
    ),
    "said, as a dry run": _one("handle_utterance", said("early night", dry_run=True)),
    "its script, in the house's own words": _one("handle_utterance", said(IN_THE_HOUSES_WORDS)),
    "a scene of its name": _a_scene_of_its_name,
    "run_scene with nothing saved": _one(
        "run_scene", {"scene": "early night", "idempotency_key": "a"}
    ),
    "undo": _after_a_lamp,
    "act on its script by id": _one("act", act("turn_on", ids=[ITS_SCRIPT.entity_id])),
    "act on its script by name": _one("act", act("turn_on", name="Early Night")),
    "act on its script, as a dry run": _one(
        "act", act("turn_on", ids=[ITS_SCRIPT.entity_id]) | {"dry_run": True}
    ),
    "act on its script and a lamp": _one(
        "act", act("turn_on", ids=[ITS_SCRIPT.entity_id, Elm.lounge_lamp])
    ),
    "act on every script of the room": _one("act", act("turn_on", domain="script")),
    "act on every script, as a dry run": _one(
        "act", act("turn_on", domain="script", area="lounge") | {"dry_run": True}
    ),
    "act on the only script of its name": _one(
        "act", act("turn_on", domain="script", name="Early Night")
    ),
    "a sentence for its script and a lamp": _one("handle_utterance", said(IN_WORDS_FOR_BOTH)),
    "find": _one("find", {"query": "early night"}),
    "find a script": _one("find", {"domain": "script"}),
    "query its script": _one("query", {"kind": "state", "entity_ids": [ITS_SCRIPT.entity_id]}),
    "query every script of the room": _one("query", {"kind": "state", "domain": "script"}),
    "what is listed": _lists,
}


@pytest.mark.parametrize("path", PATHS)
async def test_a_routine_outside_the_list_is_answered_as_one_nobody_declared(path: str) -> None:
    listed = frozenset({GOODNIGHT})
    withheld = open_cottage(
        _its_script_and_a_lit_lounge, lounge_with(routines=listed), policy=with_early_night()
    )
    never_declared = open_cottage(_a_lit_lounge, lounge_with(routines=listed))

    async with withheld as one, never_declared as other:
        there, nowhere = await PATHS[path](one), await PATHS[path](other)

        assert [answer.http_status for answer in there] == [a.http_status for a in nowhere]
        assert [answer.body for answer in there] == [answer.body for answer in nowhere]
        assert not re.search(rb"early_night(?!s)", b"".join(answer.body for answer in there))
        assert scripts_run(one) == []
        # `/metrics` takes no key, so whoever has a node's shell can read it before and after.
        assert counted(one) == counted(other)


def counted(cottage: Cottage) -> list[str]:
    """Every count so far. What is measured (a time, the size of the house) is left out."""
    metrics = cottage.telemetry.metrics
    return sorted(f"{m.metric} {dict(m.labels)}" for m in metrics if m.metric.endswith("_total"))


TOLD_APART = (
    "run_routine", "its id, said", "find", "query its script", "query every script of the room",
    "what is listed",
)  # fmt: skip


@pytest.mark.parametrize("path", TOLD_APART)
async def test_the_twins_do_tell_a_routine_that_is_there(path: str) -> None:
    """The control: for a client without a list the same requests are answered differently."""
    declared = open_cottage(_its_script_and_a_lit_lounge, policy=with_early_night())

    async with declared as one, open_cottage(_a_lit_lounge) as other:
        there, nowhere = await PATHS[path](one), await PATHS[path](other)

        assert [answer.body for answer in there] != [answer.body for answer in nowhere]


async def test_the_sentence_goes_on_to_home_assistant_as_any_sentence_does() -> None:
    def furnish(house: FakeHouse) -> None:
        heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.lounge_lamp,))
        house.script_sentence("time for bed", heard)

    async with open_cottage(furnish, lounge_with(routines=NO_ROUTINE)) as cottage:
        done = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("time for bed"))

        assert done.outcome == ("ok", None)
        assert done.detail["changed"] == [Elm.lounge_lamp]
        assert scripts_run(cottage) == []


# ------------------------------------------------------------------------------ what is taken


async def test_no_scene_is_kept_under_the_name_of_a_routine_the_client_is_not_told_of() -> None:
    """The one difference there is, and why: everybody else would be told the scene IS the routine.

    A guest's node that kept its lamps as "goodnight" would have had every other node's model,
    and its vocabulary, offer that beside the routine, or instead of it.
    """
    guest = lounge_with(routines=frozenset({WELCOME}))
    async with open_cottage(lounge_as_left, guest) as cottage:
        await save(cottage, "cooking time", key=KITCHEN_NODE_KEY)
        before = await _what_the_kitchen_is_told(cottage)

        routines = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "Good night!"})
        phrase = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "time for bed"})
        scenes = await cottage.call(LOUNGE_NODE_KEY, "save_scene", {"name": "cooking time"})

        assert routines.outcome == ("refused", "name_taken")
        assert routines.body == phrase.body == scenes.body, "it does not say WHAT has the name"
        assert [scene.name for scene in cottage.scene_store.scenes] == ["cooking time"]
        assert await _what_the_kitchen_is_told(cottage) == before


async def _what_the_kitchen_is_told(cottage: Cottage) -> list[bytes]:
    listed = await cottage.rpc(KITCHEN_NODE_KEY, "tools/list", {})
    words = await cottage.read(KITCHEN_NODE_KEY, VOCABULARY)
    run = {"scene": "goodnight", "idempotency_key": cottage.clock.now().isoformat()}
    return [listed.body, words.body, (await cottage.call(KITCHEN_NODE_KEY, "run_scene", run)).body]


# ------------------------------------------------------------------------------ what is there


async def test_a_client_is_shown_and_runs_the_routines_of_its_list_and_no_other() -> None:
    async with open_cottage(clients=lounge_with(routines=frozenset({GOODNIGHT}))) as cottage:
        listed = await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {})
        kitchen = await cottage.rpc(KITCHEN_NODE_KEY, "tools/list", {})
        words = lines_of(await cottage.read(LOUNGE_NODE_KEY, VOCABULARY))
        done = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", said("Good night."))
        refused = await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", {"routine": WELCOME, "idempotency_key": "b"}
        )

        described = {tool["name"]: tool["description"] for tool in listed.result["tools"]}
        assert described["run_routine"].endswith(
            "Routines: goodnight (lights out in every room and the heating turned down)."
        )
        everywhere = {tool["name"]: tool["description"] for tool in kitchen.result["tools"]}
        assert "welcome_home" in everywhere["run_routine"], "a list is one client's own"
        others = {"welcome home", "restart home assistant", "fountain off"}
        assert words == [phrase for phrase in LOUNGE_HEARS if phrase not in others]
        assert done.envelope == ran("goodnight", "Good night.")
        assert refused.outcome == UNKNOWN


async def test_a_client_with_no_routine_is_not_offered_the_tool_at_all() -> None:
    async with open_cottage(clients=lounge_with(routines=NO_ROUTINE)) as cottage:
        listed = await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {})
        run = {"routine": GOODNIGHT, "idempotency_key": "a"}
        called = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)
        made_up = await cottage.call(LOUNGE_NODE_KEY, "no_such_tool", run)

        assert "run_routine" not in {tool["name"] for tool in listed.result["tools"]}
        assert called.message["error"] == made_up.message["error"]
        assert called.message["error"] == {"code": -32602, "message": "Unknown tool"}
        assert scripts_run(cottage) == []


@pytest.mark.parametrize("policy", [elm_policy(), replace(elm_policy(), routines=())])
async def test_what_a_client_with_no_routine_calls_for_is_on_the_trail_all_the_same(
    policy: PolicyDocument,
) -> None:
    """The owner reads it, and a house that never had the routine does as much work for it."""
    run = {"routine": GOODNIGHT, "idempotency_key": "a"}
    async with open_cottage(clients=lounge_with(routines=NO_ROUTINE), policy=policy) as cottage:
        called = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)
        yes = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run, state="v1.x", confirm=True)
        malformed = await cottage.call(LOUNGE_NODE_KEY, "run_routine", {"routine": 7})

        assert called.body == malformed.body
        assert {a.message["error"]["message"] for a in (called, yes, malformed)} <= {
            "Unknown tool",
            "Invalid or expired requestState",  # the seal's answer, whatever the tool
        }
        (decided,) = cottage.records(AuditKind.DECISION)
        declared = bool(policy.routines)
        true_reason = ReasonCode.OUT_OF_SCOPE if declared else ReasonCode.UNKNOWN_ROUTINE
        assert decided.reason is true_reason
        assert decided.routine == (GOODNIGHT if declared else None)
        refused = [(r.tool, r.reason) for r in cottage.records(AuditKind.TOOL_CALL)]
        assert refused == [
            (EntryPoint.RUN_ROUTINE, ReasonCode.UNKNOWN_ROUTINE),
            (EntryPoint.RUN_ROUTINE, ReasonCode.INVALID_ARGUMENTS),
        ]
        assert scripts_run(cottage) == []


async def test_a_tool_no_client_is_offered_leaves_the_trail_it_did() -> None:
    """A file with neither key: `run_routine` of a house with no routine is any unknown tool."""
    run = {"routine": GOODNIGHT, "idempotency_key": "a"}
    async with open_cottage(policy=replace(elm_policy(), routines=())) as cottage:
        called = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)

        assert called.message["error"] == {"code": -32602, "message": "Unknown tool"}
        assert {r.kind for r in cottage.audit.records} == {AuditKind.CONFIG}


async def test_a_list_edited_while_the_server_runs_holds_from_the_next_call() -> None:
    async with open_cottage() as cottage:
        run = {"routine": GOODNIGHT, "idempotency_key": "a"}
        assert (await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)).outcome == ("ok", None)

        await cottage.edit_clients(lounge_with(routines=frozenset({WELCOME})))
        again = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run | {"idempotency_key": "b"})

        assert again.outcome == UNKNOWN
        assert len(scripts_run(cottage)) == 1


async def test_a_routine_taken_off_the_list_while_its_question_is_open_does_not_run() -> None:
    asks = {"confirm": ClientConfirm.ROUTINES}
    async with open_cottage(clients=lounge_with(**asks)) as cottage:
        run = {"routine": GOODNIGHT, "idempotency_key": "a"}
        asked = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)

        await cottage.edit_clients(lounge_with(**asks, routines=frozenset({WELCOME})))
        yes = await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", run, state=asked.state, confirm=True
        )

        assert yes.outcome == UNKNOWN, "by then there is no such routine, a yes or not"
        assert scripts_run(cottage) == []


async def test_the_true_reason_is_on_the_trail_and_with_the_operator() -> None:
    async with open_cottage(clients=lounge_with(routines=frozenset({WELCOME}))) as cottage:
        for routine in ("goodnight", "no_such_routine"):
            run = {"routine": routine, "idempotency_key": routine}
            assert (await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)).outcome == UNKNOWN
        rows = await cottage.call(LAPTOP_KEY, "registry_list", {"kind": "clients"}, mount=OPERATOR)

        left_out, nobodys = cottage.records(AuditKind.DECISION)
        assert (left_out.reason, left_out.routine) == (ReasonCode.OUT_OF_SCOPE, GOODNIGHT)
        assert (nobodys.reason, nobodys.routine) == (ReasonCode.UNKNOWN_ROUTINE, None)
        told = {record.reason for record in cottage.records(AuditKind.TOOL_CALL)}
        assert ReasonCode.UNKNOWN_ROUTINE in told
        assert ReasonCode.OUT_OF_SCOPE not in told
        shown = {row["id"]: row for row in rows.detail["rows"]}
        assert shown["lounge-node"]["routines"] == ["welcome_home"]
        assert "routines" not in shown["kitchen-node"]
        assert "confirm" not in shown["kitchen-node"]


async def test_the_operator_is_told_what_the_client_gets_and_why_its_script_is_not_there() -> None:
    async def explained(targets: dict[str, Any]) -> dict[str, Any]:
        asked_for = {"client": "lounge-node", "action": {"action": "turn_on", "targets": targets}}
        told = await cottage.call(LAPTOP_KEY, "policy_explain", asked_for, mount=OPERATOR)
        return told.detail

    policy, listed = with_early_night(), lounge_with(routines=frozenset({GOODNIGHT}))
    async with open_cottage(_its_script_and_a_lit_lounge, listed, policy=policy) as cottage:
        its_script = await explained({"entity_ids": [ITS_SCRIPT.entity_id]})
        every_script = await explained({"domain": "script"})
        nothing = await explained({"name": "no such thing"})

        assert (its_script["outcome"], its_script["reason"]) == ("refused", "out_of_scope")
        assert [v["entity_id"] for v in every_script["verdicts"]] == [NOBODYS_SCRIPT.entity_id]
        assert nothing == {"resolution": "no_match", "admission": None}


# ------------------------------------------------------------------------------------------------
# A client that is asked first.
# ------------------------------------------------------------------------------------------------


async def ask_and_say(
    cottage: Cottage, tool: str, arguments: dict[str, Any], *, yes: bool = True
) -> tuple[str, Answer]:
    """Make a call that asks first, answer it, and return the question and the final answer."""
    asked = await cottage.call(LOUNGE_NODE_KEY, tool, arguments)
    assert asked.outcome == ASKED, asked.message
    form = asked.result["inputRequests"]["confirm"]["params"]
    assert form["message"] == asked.envelope["say"], "the form and the envelope say the same"
    done = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, state=asked.state, confirm=yes)
    return asked.envelope["say"], done


async def test_a_client_that_is_always_asked_first_hears_what_a_yes_would_do() -> None:
    def furnish(house: FakeHouse) -> None:
        lounge_as_left(house)
        heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.lounge_lamp,))
        house.script_sentence("light the lamp", heard)

    async with open_cottage(furnish, lounge_with(confirm=ClientConfirm.ALWAYS)) as cottage:
        await save(cottage, "date night")
        everything = [f"light.lounge_{each}" for each in ("ceiling", "lamp", "shelf")]
        scene = {"scene": "date night", "idempotency_key": "e"}

        off, done = await ask_and_say(cottage, "act", act("turn_off", "a", ids=everything))
        back, undone = await ask_and_say(cottage, "undo", {"idempotency_key": "b"})
        lamp, lit = await ask_and_say(cottage, "handle_utterance", said("light the lamp", "c"))
        night, slept = await ask_and_say(cottage, "handle_utterance", said("Good night.", "d"))
        kept, ran_it = await ask_and_say(cottage, "run_scene", scene)

        assert off == "Shall I turn off the lights in the Lounge?"
        assert back == "Shall I turn on the Lounge Ceiling and the Lounge Lamp?"
        assert lamp == "Shall I turn on the Lounge Lamp?"
        assert night == "Shall I run goodnight?"
        assert kept == "Shall I set the lights in the Lounge as they were saved?"
        assert {each.outcome for each in (done, undone, lit, slept, ran_it)} == {("ok", None)}
        assert scripts_run(cottage) == [Elm.goodnight]


async def test_a_no_runs_nothing_and_what_only_reads_is_not_asked_about() -> None:
    async with open_cottage(clients=lounge_with(confirm=ClientConfirm.ALWAYS)) as cottage:
        _, declined = await ask_and_say(
            cottage, "act", act("turn_on", ids=[Elm.lounge_lamp]), yes=False
        )
        found = await cottage.call(LOUNGE_NODE_KEY, "find", {"query": "lamp"})

        assert declined.outcome == ("refused", "confirmation_declined")
        assert cottage.link.service_calls == ()
        assert found.outcome == ("ok", None)


async def test_asked_before_routines_only_the_rest_runs_at_once() -> None:
    async with open_cottage(clients=lounge_with(confirm=ClientConfirm.ROUTINES)) as cottage:
        lamp = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", ids=[Elm.lounge_lamp]))
        run = {"routine": GOODNIGHT, "idempotency_key": "b"}
        dry = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run | {"dry_run": True})
        question, done = await ask_and_say(cottage, "run_routine", run)

        assert lamp.outcome == ("ok", None)
        assert (dry.outcome, dry.detail["would_need"]) == (("ok", None), "soft")
        assert question == "Shall I run goodnight?"
        assert done.envelope == ran("goodnight", "Good night.")


async def test_the_trail_says_which_decisions_the_clients_own_rule_asked_about() -> None:
    always = {"confirm": ClientConfirm.ALWAYS}
    kitchen = replace(kitchen_node(), **always)
    document = edited_clients("kitchen-node", client_entry(kitchen, KITCHEN_NODE_KEY))
    async with open_cottage(clients=document) as cottage:
        arguments = act("turn_on", "a", ids=[Elm.kitchen_ceiling])
        asked = await cottage.call(KITCHEN_NODE_KEY, "act", arguments)
        await cottage.call(KITCHEN_NODE_KEY, "act", arguments, state=asked.state, confirm=True)
        await cottage.call(KITCHEN_NODE_KEY, "act", act("open", "b", ids=[Elm.lounge_blind]))
        await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", "c", ids=[Elm.lounge_lamp]))

        question, let_run, press, other = cottage.records(AuditKind.DECISION)
        assert question.confirm is let_run.confirm is ClientConfirm.ALWAYS
        assert press.confirm is None, "the button is policy's own, whatever the entry says"
        assert other.confirm is None
        minted, consumed, wants_a_press = cottage.records(AuditKind.CHALLENGE)
        assert minted.confirm is consumed.confirm is ClientConfirm.ALWAYS
        assert wants_a_press.confirm is None


async def test_the_trail_of_a_routine_named_in_a_sentence_says_that_its_rule_asked() -> None:
    async with open_cottage(clients=lounge_with(confirm=ClientConfirm.ROUTINES)) as cottage:
        await ask_and_say(cottage, "handle_utterance", said("Good night."))
        asks_by_itself = act("turn_on", "b", ids=[Elm.lounge_lamp])
        await cottage.call(LOUNGE_NODE_KEY, "act", asks_by_itself, claims=turn(wake_word=False))

        minted, consumed, policys = cottage.records(AuditKind.CHALLENGE)
        assert minted.confirm is consumed.confirm is ClientConfirm.ROUTINES
        assert policys.confirm is None, "policy asks about a lamp in a turn with no wake word"


async def test_each_tool_the_rule_covers_says_that_the_server_asks() -> None:
    async def told(confirm: ClientConfirm | None) -> set[str]:
        async with open_cottage(lounge_as_left, lounge_with(confirm=confirm)) as cottage:
            await save(cottage, "date night")  # a scene is named after what is said here
            listed = await cottage.rpc(LOUNGE_NODE_KEY, "tools/list", {})
            tools = {tool["name"]: tool["description"] for tool in listed.result["tools"]}
            assert "date night" in tools["run_scene"]
            return {name for name, words in tools.items() if "asks the person before it" in words}

    assert await told(None) == set()
    assert await told(ClientConfirm.ROUTINES) == {"run_routine"}
    assert await told(ClientConfirm.ALWAYS) == {"run_routine", "act", "undo", "run_scene"}


async def test_a_question_takes_the_place_of_a_press_in_its_own_conversation_only() -> None:
    """One open question per client: with more questions, that rule is met more often."""
    kitchen = replace(kitchen_node(), confirm=ClientConfirm.ALWAYS)
    document = edited_clients("kitchen-node", client_entry(kitchen, KITCHEN_NODE_KEY))
    blind = act("open", "a", ids=[Elm.lounge_blind])
    lamp = act("turn_on", "b", ids=[Elm.kitchen_ceiling])
    async with open_cottage(clients=document) as cottage:
        press = await cottage.call(KITCHEN_NODE_KEY, "act", blind)

        elsewhere = await cottage.call(KITCHEN_NODE_KEY, "act", lamp, claims=turn("upstairs"))
        here = await cottage.call(KITCHEN_NODE_KEY, "act", lamp)
        walked_for_nothing = await cottage.call(KITCHEN_NODE_KEY, "act", blind, state=press.state)

        assert elsewhere.outcome == ("refused", "challenge_mint_limited")
        assert here.outcome == ASKED
        assert walked_for_nothing.outcome == ("refused", "challenge_unknown")


async def test_an_entry_edited_during_the_round_confirms_nothing() -> None:
    async with open_cottage(clients=lounge_with(confirm=ClientConfirm.ALWAYS)) as cottage:
        arguments = act("turn_on", ids=[Elm.lounge_lamp])
        asked = await cottage.call(LOUNGE_NODE_KEY, "act", arguments)

        await cottage.edit_clients(lounge_with())
        yes = await cottage.call(LOUNGE_NODE_KEY, "act", arguments, state=asked.state, confirm=True)

        assert yes.outcome == ("refused", "policy_changed")
        assert cottage.link.service_calls == ()


async def test_a_key_without_house_act_is_turned_away_and_not_asked() -> None:
    reads_only = frozenset({Scope.HOUSE_READ, Scope.NODE_SELF})
    narrowed = lounge_with(confirm=ClientConfirm.ALWAYS, scopes=reads_only)
    async with open_cottage(clients=narrowed) as cottage:
        refused = await cottage.call(LOUNGE_NODE_KEY, "act", act("turn_on", ids=[Elm.lounge_lamp]))

        assert refused.error_code == -32602
        assert EntryPoint.ACT not in {r.tool for r in cottage.records(AuditKind.DECISION)}
