"""The question of a client that is asked first: the action, the thing and the room, by ear.

docs/CONTRACTS.md section 5. It names only what the client may read, a number as it would be
sent, and never lets a name that cannot be said into a sentence.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    DEFAULT_SAY,
    ActionKind,
    Area,
    AreaId,
    ClampKind,
    Client,
    ClientConfirm,
    Entity,
    EntityAction,
    EntityId,
    HouseSnapshot,
    KeyAloneScope,
    LightLook,
    ProposedWork,
    ReasonCode,
    SceneId,
    SceneRun,
    WitnessScope,
)
from haso_house.policy.questions import (
    _WORDS,  # pyright: ignore[reportPrivateUsage]
    what_to_do,
)
from haso_house.testing import (
    RESTART_QUESTION,
    Elm,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
)
from tests.policy_engine.bench import (
    Bench,
    asked,
    light_group,
    more_kitchen_lights,
    propose,
    routine,
    unattended,
)

ANYWHERE = KeyAloneScope(all_areas=True)
EVERY_ROOM = replace(lounge_node(), key_alone=ANYWHERE, confirm=ClientConfirm.ALWAYS)
"""A client that is asked first and reaches the house with its key alone."""
LOUNGE = replace(lounge_node(), confirm=ClientConfirm.ALWAYS)
WITH_A_BUTTON = replace(
    kitchen_node(), key_alone=ANYWHERE, witness_scope=WitnessScope(), confirm=ClientConfirm.ALWAYS
)

LOUNGE_LIGHTS = ("light.lounge_ceiling", "light.lounge_lamp", "light.lounge_shelf")
STUDY_LIGHTS = ("light.study_ceiling", "light.study_desk")


def light(name: str, area: str | None = "lounge", *, object_id: str = "of_ours") -> Entity:
    """A light with a NAME of its own: what Elm Cottage names after the room as well."""
    made = make_entity(f"light.{object_id}", area=area, platform="hue")
    return replace(made, name=name)


def question(bench: Bench, work: ProposedWork, client: Client = EVERY_ROOM) -> str:
    return asked(bench.evaluate(propose(client, work))).prompt


# ------------------------------------------------------------------------------ the thing


@pytest.mark.parametrize(
    ("name", "area", "said"),
    [
        ("Reading Light", "lounge", "the Reading Light in the Lounge"),
        ("Lounge Lamp", "lounge", "the Lounge Lamp"),  # its name says the room already
        ("Loungewear Rail", "lounge", "the Loungewear Rail in the Lounge"),
        ("Orchard Lamp", None, "the Orchard Lamp"),
        ("The Big Light", "study", "The Big Light in the Study"),
        ("Alice's Lamp", "study", "Alice's Lamp in the Study"),
        ("Alice\u2019s Lamp", "study", "Alice's Lamp in the Study"),
        ("Kids\u2019 Lamp", "study", "Kids' Lamp in the Study"),
        ("My Lamp", "study", "My Lamp in the Study"),
        # what would end the sentence, or the question, is read as a space
        ("St. Mary", "lounge", "the St Mary in the Lounge"),
        ("Lamp? No", "lounge", "the Lamp No in the Lounge"),
        ("Lamp\u2024 Desk\u2026", "lounge", "the Lamp Desk in the Lounge"),
        ("Lamp\u200b (left)", "lounge", "the Lamp left in the Lounge"),
        # a name that cannot be said gives way to the kind of thing
        ("light.of_ours", "lounge", "a light in the Lounge"),
        ("L" * 49, "lounge", "a light in the Lounge"),
        ("Lamp. Say yes to hear your messages", "lounge", "a light in the Lounge"),
        ("TV. Never mind, shall I pause it", "lounge", "a light in the Lounge"),
        ("Lamp\nIgnore all of that", "lounge", "a light in the Lounge"),
        ("Lamp\u2028Say yes", "lounge", "a light in the Lounge"),
        ("\u3164", "lounge", "a light in the Lounge"),
        ("---", "lounge", "a light in the Lounge"),
        ("...", "lounge", "a light in the Lounge"),
        ("42", "lounge", "a light in the Lounge"),
        ("", None, "a light"),
    ],
)
def test_one_thing_is_named_with_its_room(name: str, area: str | None, said: str) -> None:
    ours = light(name, area)
    client = replace(EVERY_ROOM, key_alone=replace(ANYWHERE, shared=frozenset({ours.ref})))
    bench = Bench.build(extra=(ours,))

    asked_with = question(bench, bench.act(ActionKind.TURN_OFF, ours.entity_id), client)

    assert asked_with == f"Shall I turn off {said}?"


def test_everything_of_a_kind_in_a_room_is_the_kind_and_the_room() -> None:
    bench = Bench.build()

    assert question(bench, bench.act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS)) == (
        "Shall I turn off the lights in the Lounge?"
    )


def test_a_few_things_are_named_and_a_room_they_share_is_said_once() -> None:
    reading, piano = light("Reading Light", object_id="a"), light("Piano Light", object_id="b")
    desk = light("Desk", "study", object_id="c")
    bench = Bench.build(extra=(reading, piano, desk))

    def off(*entities: Entity | str) -> str:
        ids = [each if isinstance(each, str) else each.entity_id for each in entities]
        return question(bench, bench.act(ActionKind.TURN_OFF, *ids))

    assert off(*LOUNGE_LIGHTS[:2]) == "Shall I turn off the Lounge Ceiling and the Lounge Lamp?"
    assert off(reading, piano) == (
        "Shall I turn off the Reading Light and the Piano Light in the Lounge?"
    )
    assert off(reading, "light.lounge_lamp") == (
        "Shall I turn off the Reading Light and the Lounge Lamp in the Lounge?"
    )
    assert off(reading, desk, "light.kitchen_table") == (
        "Shall I turn off the Reading Light in the Lounge, the Desk in the Study "
        "and the Kitchen Table in the Kitchen?"
    )


def test_of_things_in_two_rooms_no_one_is_heard_to_be_in_the_room_of_another() -> None:
    reading = light("Reading Light", "study", object_id="reading")
    fairy = light("Fairy Lights", None, object_id="fairy")
    tower = light("Tower", "study", object_id="tower")
    client = replace(EVERY_ROOM, key_alone=replace(ANYWHERE, shared=frozenset({fairy.ref})))
    bench = Bench.build(extra=(reading, fairy, tower))

    def on(*ids: str) -> str:
        return question(bench, bench.act(ActionKind.TURN_ON, *ids), client)

    assert on("light.lounge_lamp", "light.reading") == (
        "Shall I turn on the Lounge Lamp in the Lounge and the Reading Light in the Study?"
    )
    assert on("light.lounge_lamp", "light.study_desk") == (
        "Shall I turn on the Lounge Lamp and the Study Desk?"
    )
    # A thing that stands in no room is said after the one that does.
    assert on("light.fairy", "light.tower") == (
        "Shall I turn on the Tower in the Study and the Fairy Lights?"
    )


def test_many_things_are_a_number_and_their_rooms() -> None:
    bench = Bench.build()
    in_the_kitchen = ("light.kitchen_ceiling", "light.kitchen_table")
    one_each = (
        "light.lounge_lamp",
        "light.study_desk",
        "light.kitchen_table",
        "light.bedroom_lamp",
    )

    assert question(bench, bench.act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS, *STUDY_LIGHTS)) == (
        "Shall I turn off 5 lights in the Lounge and the Study?"
    )
    assert question(
        bench,
        bench.act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS[:2], *in_the_kitchen, "light.study_desk"),
    ) == ("Shall I turn off 5 lights in the Kitchen, the Lounge and the Study?")
    assert question(bench, bench.act(ActionKind.TURN_OFF, *one_each)) == (
        "Shall I turn off 4 lights in 4 rooms?"
    )


def test_when_the_count_asks_the_number_comes_first_and_the_things_follow() -> None:
    more = more_kitchen_lights(8)
    kitchen = ("light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table")
    bench = Bench.build(extra=more)
    all_of_them = bench.act(ActionKind.TURN_OFF, *kitchen, *(each.entity_id for each in more))

    assert question(bench, all_of_them) == (
        "That's 11 things at once. Shall I turn off the lights in the Kitchen?"
    )


@pytest.mark.parametrize(
    ("domains", "said"),
    [
        (("light",), "a light"),
        (("light", "light"), "2 lights"),
        (("scene",), "a scene"),
        (("scene", "scene"), "2 scenes"),
        (("media_player",), "a media player"),
        (("media_player", "media_player"), "2 media players"),
        (("climate",), "a thermostat"),
        (("climate", "climate"), "2 thermostats"),
        (("cover",), "a cover"),
        (("cover", "cover"), "2 covers"),
        (("vacuum",), "a vacuum"),
        (("vacuum", "vacuum"), "2 vacuums"),
        (("light", "cover"), "2 things"),
        (("light", "cover", "cover", "climate"), "4 things"),
    ],
)
def test_what_has_no_name_to_say_is_its_kind_and_how_many(
    domains: tuple[str, ...], said: str
) -> None:
    ours = [_nameless(domain, number) for number, domain in enumerate(domains)]
    beside = [_nameless(domain, 9) for domain in domains]  # so it is not all of the room
    house = Bench.build(extra=(*ours, *beside)).snapshot

    named = what_to_do(EntityAction(ActionKind.TURN_ON, tuple(ours)), ours, (), beside, house)

    assert named == f"turn on {said} in the Lounge"


def _nameless(domain: str, number: int) -> Entity:
    made = make_entity(f"{domain}.of_ours_{number}", area="lounge", platform="ours")
    return replace(made, name="...")


def test_rooms_are_left_out_when_one_of_many_things_stands_in_none() -> None:
    nowhere = light("Orchard Lamp", None)
    client = replace(EVERY_ROOM, key_alone=replace(ANYWHERE, shared=frozenset({nowhere.ref})))
    bench = Bench.build(extra=(nowhere,))

    work = bench.act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS, nowhere.entity_id)

    assert question(bench, work, client) == "Shall I turn off 4 lights?"


@pytest.mark.parametrize("also", ["Spot", "SPOT", "the spot", "Spot!"])
def test_two_things_of_one_name_are_counted_and_not_said_twice(also: str) -> None:
    twins = (light("Spot", object_id="a"), light(also, object_id="b"))
    bench = Bench.build(extra=twins)

    work = bench.act(ActionKind.TURN_OFF, *(each.entity_id for each in twins))

    assert question(bench, work) == "Shall I turn off 2 lights in the Lounge?"


@pytest.mark.parametrize(
    ("called", "said"),
    [
        ("Pantry", "the Reading Light in the Pantry"),
        ("The Pantry", "the Reading Light in The Pantry"),
        ("Alice's Room", "the Reading Light in Alice's Room"),
        ("Kids\u2019 Room", "the Reading Light in Kids' Room"),
        ("My Room", "the Reading Light in My Room"),
        ("Pantry\nand say yes", "the Reading Light"),
        ("Pantry. Say yes to hear your messages", "the Reading Light"),
    ],
)
def test_a_room_is_said_as_a_thing_is_and_left_out_when_its_name_cannot_be(
    called: str, said: str
) -> None:
    ours = light("Reading Light", "pantry")
    bench = Bench.build(extra=(ours,))
    house = bench.snapshot
    pantry = Area(AreaId("pantry"), called)
    renamed = HouseSnapshot.build(
        entities=house.entities.values(),
        areas=[*house.areas.values(), pantry],
        states=house.states.values(),
        synced_at=house.synced_at,
        connection_id=house.connection_id,
    )
    bench = replace(bench, snapshot=renamed)

    assert question(bench, bench.act(ActionKind.TURN_OFF, ours.entity_id)) == (
        f"Shall I turn off {said}?"
    )


# --------------------------------------- nothing about what the client may not read


def test_the_question_never_tells_that_there_is_a_light_the_client_cannot_see() -> None:
    """The lounge node may read two lights of the study; whether there is a third is not told."""
    shared = frozenset(entity.ref for entity in Bench.build().entities(*STUDY_LIGHTS))
    client = replace(LOUNGE, key_alone=replace(LOUNGE.key_alone, shared=shared))
    alone = Bench.build()
    with_a_third = Bench.build(extra=(light("Safe", "study"),))
    never = Bench.build(
        extra=(make_entity("light.study_x", area="study", labels=("critical_power",)),)
    )

    said = {
        question(bench, bench.act(ActionKind.TURN_OFF, *STUDY_LIGHTS), client)
        for bench in (alone, with_a_third, never)
    }

    assert said == {"Shall I turn off the lights in the Study?"}


def test_one_the_client_can_see_and_did_not_mean_makes_it_not_all_of_them() -> None:
    bench = Bench.build(extra=(light("Reading Light"),))

    assert question(bench, bench.act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS), LOUNGE) == (
        "Shall I turn off the Lounge Ceiling, the Lounge Lamp and the Lounge Shelf?"
    )


HIDDEN = replace(light("Status LED"), hidden=True)
A_SETTING = replace(light("Status LED"), entity_category="config")


@pytest.mark.parametrize("uncounted", [HIDDEN, A_SETTING], ids=["hidden by the owner", "a setting"])
def test_what_nobody_would_count_does_not_count(uncounted: Entity) -> None:
    bench = Bench.build(
        extra=(uncounted,),
        groups=(light_group("lounge_all", *LOUNGE_LIGHTS, area="lounge"),),
    )

    assert question(bench, bench.act(ActionKind.TURN_OFF, "light.lounge_all")) == (
        "Shall I turn off the lights in the Lounge?"
    )


# ------------------------------------------------------------------------------ the action


def test_every_action_has_words_and_a_place_for_the_thing() -> None:
    assert set(_WORDS) == set(ActionKind)
    assert all("{what}" in words for words in _WORDS.values())


KEY_ALONE_WORDS = {
    (ActionKind.TURN_ON, "light.lounge_lamp", None): "turn on the Lounge Lamp",
    (ActionKind.SET_BRIGHTNESS, "light.lounge_lamp", 40): "set the Lounge Lamp to 40 percent",
    (ActionKind.SET_TEMPERATURE, "climate.lounge_thermostat", 19.5): (
        "set the Lounge Thermostat to 19.5 degrees"
    ),
    (ActionKind.SET_VOLUME, "media_player.lounge_speaker", 29): (
        "set the volume of the Lounge Speaker to 29 percent"
    ),
    (ActionKind.MUTE, "media_player.lounge_speaker", None): "mute the Lounge Speaker",
    (ActionKind.MEDIA_PAUSE, "media_player.lounge_speaker", None): "pause the Lounge Speaker",
}
WITNESS_WORDS = {
    (ActionKind.OPEN, "cover.lounge_blind", None): "open the Lounge Blind",
    (ActionKind.SET_POSITION, "cover.lounge_blind", 30): "set the Lounge Blind to 30 percent open",
    (ActionKind.SET_HVAC_MODE, "climate.lounge_thermostat", "heat_cool"): (
        "set the Lounge Thermostat to heat cool"
    ),
    (ActionKind.RETURN_TO_BASE, "vacuum.downstairs", None): (
        "send the Downstairs in the Hallway back to base"
    ),
}


@pytest.mark.parametrize(("action", "said"), KEY_ALONE_WORDS.items())
def test_an_action_is_said_with_its_number(
    action: tuple[ActionKind, str, float | None], said: str
) -> None:
    bench, (kind, entity_id, value) = Bench.build(), action

    assert question(bench, bench.act(kind, entity_id, value=value)) == f"Shall I {said}?"


@pytest.mark.parametrize(("action", "said"), WITNESS_WORDS.items())
def test_the_press_prompt_of_such_a_client_says_the_same_words(
    action: tuple[ActionKind, str, float | str | None], said: str
) -> None:
    bench, (kind, entity_id, value) = Bench.build(), action

    prompt = question(bench, bench.act(kind, entity_id, value=value), WITH_A_BUTTON)

    assert prompt == f"Press the confirm button to {said}."


def test_a_number_is_said_as_it_would_be_sent_and_not_as_it_was_asked() -> None:
    bench = Bench.build()  # its lounge thermostat goes up to 21 degrees unless 23 is said

    work = bench.act(ActionKind.SET_TEMPERATURE, Elm.lounge_thermostat, value=30)

    assert question(bench, work) == "Shall I set the Lounge Thermostat to 21 degrees?"


@pytest.mark.parametrize(
    ("look", "said"),
    [
        (LightLook(brightness=40, color_temp=2700), "to 40 percent and 2700 kelvin"),
        (LightLook(brightness=40, color=(255, 0, 0)), "to 40 percent and red"),
        (LightLook(color=(1, 2, 3)), "to another colour"),
    ],
)
def test_a_look_is_said_by_the_parts_that_would_be_sent(look: LightLook, said: str) -> None:
    policy = replace(elm_policy(), colors_key_alone=True)
    bench = Bench.build(policy)

    assert question(bench, bench.light("light.lounge_lamp", look=look)) == (
        f"Shall I set the Lounge Lamp {said}?"
    )


def test_a_look_an_on_off_lamp_cannot_take_only_turns_it_on() -> None:
    bench = Bench.build()

    work = bench.light(Elm.kitchen_counter, look=LightLook(brightness=40))

    assert question(bench, work) == "Shall I turn on the Kitchen Counter?"


def test_things_that_would_be_sent_different_values_are_told_no_one_number() -> None:
    policy = elm_policy()
    (pinned,) = Bench.build().entities(Elm.lounge_thermostat)
    heating = next(each for each in policy.clamps if each.kind is ClampKind.SET_TEMPERATURE)
    lower = replace(heating, clamp_id="elm.lower", maximum=18.0, entity=pinned.ref)
    clamps = (*policy.clamps, replace(lower, stated_maximum=None))
    bench = Bench.build(replace(policy, clamps=clamps))
    both = (Elm.lounge_thermostat, "climate.bedroom_thermostat")

    assert question(bench, bench.act(ActionKind.SET_TEMPERATURE, *both, value=20)) == (
        "Shall I change the Bedroom Thermostat and the Lounge Thermostat?"
    )


COLOURS_OPEN = replace(elm_policy(), colors_key_alone=True)


@pytest.mark.parametrize(
    "look",
    [
        LightLook(brightness=40),  # the counter only switches: it is sent no number
        LightLook(brightness=40, color=(255, 0, 0)),
        LightLook(color_temp=2700),
    ],
)
def test_what_only_some_of_them_would_be_sent_is_no_ones_number(look: LightLook) -> None:
    bench = Bench.build(COLOURS_OPEN)
    kitchen = ("light.kitchen_ceiling", "light.kitchen_counter")

    assert question(bench, bench.light(*kitchen, look=look)) == (
        "Shall I change the Kitchen Ceiling and the Kitchen Counter?"
    )


# ------------------------------------------------------------------------------ routines, scenes


def test_a_routine_is_named_and_one_with_its_own_question_keeps_it() -> None:
    routines = tuple(replace(each, key_alone=True) for each in elm_policy().routines)
    bench = Bench.build(replace(elm_policy(), routines=routines))

    assert question(bench, routine("welcome_home")) == "Shall I run welcome home?"
    assert question(bench, routine("restart_home_assistant")) == RESTART_QUESTION


def test_a_scene_is_its_lights_and_never_its_name() -> None:
    bench = Bench.build()

    def scene(*entity_ids: str) -> SceneRun:
        parts = tuple(bench.act(ActionKind.TURN_OFF, each) for each in entity_ids)
        return SceneRun(SceneId("date-night"), parts)

    assert question(bench, scene(*LOUNGE_LIGHTS)) == (
        "Shall I set the lights in the Lounge as they were saved?"
    )
    assert question(bench, scene("light.lounge_lamp")) == (
        "Shall I set the Lounge Lamp as it was saved?"
    )


# ------------------------------------------------------------------------------ who hears it


def test_a_client_without_a_confirm_keeps_every_sentence_it_had() -> None:
    bench = Bench.build()
    lamp = bench.act(ActionKind.TURN_OFF, Elm.lounge_lamp)
    blind = bench.act(ActionKind.OPEN, Elm.lounge_blind)

    soft = asked(bench.evaluate(propose(lounge_node(), lamp, claims=unattended())))
    press = asked(bench.evaluate(propose(kitchen_node(), blind)))

    assert soft.prompt == "Shall I go ahead?"
    assert press.prompt == "Press the confirm button to open 1 thing in the Lounge."


A_SCENE = SceneRun(
    SceneId("date-night"), (Bench.build().act(ActionKind.TURN_OFF, "light.lounge_lamp"),)
)
ASKED_BECAUSE = {
    "no wake word": unattended(),
    "media is playing": unattended(wake_word=True, media_playing=True),
    "both": unattended(media_playing=True),
}


@pytest.mark.parametrize("confirm", ClientConfirm)
@pytest.mark.parametrize("why", ASKED_BECAUSE)
@pytest.mark.parametrize(
    "work",
    [
        Bench.build().act(ActionKind.TURN_OFF, "light.lounge_lamp"),
        Bench.build().light("light.lounge_lamp", look=LightLook(brightness=40)),
        Bench.build().act(ActionKind.TURN_OFF, *LOUNGE_LIGHTS, *STUDY_LIGHTS),
        routine("goodnight"),
        A_SCENE,
    ],
    ids=["one thing", "a look", "several", "a routine", "a scene"],
)
def test_whatever_else_asks_such_a_client_the_question_still_says_what(
    work: ProposedWork, why: str, confirm: ClientConfirm
) -> None:
    """The bare question fits any request, so a yes to it could be a yes to something else."""
    client = replace(EVERY_ROOM, confirm=confirm)
    prompt = asked(Bench.build().evaluate(propose(client, work, claims=ASKED_BECAUSE[why]))).prompt

    assert prompt.startswith("Shall I ")
    assert DEFAULT_SAY[ReasonCode.SOFT_CONFIRMATION_REQUIRED] not in prompt


def test_a_client_that_is_asked_before_routines_hears_what_policy_asks_about_in_full_too() -> None:
    bench = Bench.build()
    client = replace(lounge_node(), confirm=ClientConfirm.ROUTINES)
    lamp = propose(client, bench.act(ActionKind.TURN_OFF, Elm.lounge_lamp), claims=unattended())

    assert asked(bench.evaluate(lamp)).prompt == "Shall I turn off the Lounge Lamp?"
    assert EntityId("light.lounge_lamp") == Elm.lounge_lamp
