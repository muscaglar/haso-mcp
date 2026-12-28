"""`send_to_phone` over the in-memory Home Assistant, as a person uses it; household.yaml's phones.

A note goes to a person household.yaml lists, by name, and to nobody else. It is a household WRITE:
refused once the conversation has read untrusted content, before anything leaves. Nothing of it,
not the words, the place, the person or the phone, is audited or logged.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from haso_house.domain import (
    PHONE_TEXT_LENGTHS,
    CallContext,
    CallService,
    ClientId,
    EntryPoint,
    EnvelopeStatus,
    HouseService,
    MapsApp,
    NotifyPhone,
    PhoneMessageRequest,
    ReasonCode,
    SessionId,
    TaintCause,
    TravelMode,
    TurnClaims,
)
from haso_house.ha import PhoneHa
from haso_house.household import HouseholdConfigError, HouseholdDesk, parse_household
from haso_house.ports import HaRequestFailedError, LogEvent
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    RecordingCallGuard,
    RecordingTaintLedger,
    RecordingTelemetry,
    call_context,
    clean_claims,
    elm_cottage,
    kitchen_node,
)
from tests.household.unasked import UnaskedPhones

SESSION = (ClientId("kitchen-node"), SessionId("session-1"))
WAIT_S = 5.0  # a real-time bound on a wait that needs none: a stuck one fails instead of hanging
ALICE, BEN = "mobile_app_alice_phone", "mobile_app_ben_phone"
PEOPLE: list[dict[str, object]] = [
    {"name": "Alice", "notify": ALICE},
    {"name": "Ben", "notify": BEN, "maps": "google"},
]
MILL = "Old Mill, Elm Lane"
TAG = "haso-route-d50bf37d52b6"
WORDS = "Dinner is at seven."
SUPPER = PhoneMessageRequest("alice", WORDS, destination=MILL, mode=TravelMode.WALKING)


class Rig:
    def __init__(self, *, reads_taint: bool = True) -> None:
        self.guard, self.taint = RecordingCallGuard(), RecordingTaintLedger()
        self.telemetry, self.clock = RecordingTelemetry(), FakeClock()
        self.house = elm_cottage(self.clock)
        self.house.phones = {ALICE: [], BEN: []}
        self.link = FakeHaLink(self.house, self.clock)
        config = parse_household({"phones": {"people": PEOPLE}}).phones
        assert config is not None
        desk = HouseholdDesk(
            self.guard, self.taint, self.clock, self.telemetry, reads_taint=reads_taint
        )
        actions = [person.notify for person in config.people]
        self.phones = UnaskedPhones(desk, PhoneHa(self.link, actions), config)

    def ctx(self, claims: TurnClaims | None = None) -> CallContext:
        # The adapter's tool is deliberately wrong: the use case fixes its own.
        return call_context(kitchen_node(), EntryPoint.FIND, claims=claims)

    def sent(self) -> int:
        return sum(len(notes) for notes in self.house.phones.values())


@pytest.fixture
def rig() -> Rig:
    return Rig()


async def test_send_alice_directions_to_the_old_mill_on_foot(rig: Rig) -> None:
    link = "https://maps.apple.com/directions?destination=Old%20Mill%2C%20Elm%20Lane&mode=walking"

    answer = await rig.phones.send_to_phone(rig.ctx(), SUPPER)

    assert (answer.status, answer.say, answer.detail) == (
        EnvelopeStatus.OK,
        "Sent to Alice's phone.",
        None,
    )
    assert rig.house.phones == {
        ALICE: [
            {
                "message": WORDS,
                "title": MILL,
                "data": {"url": link, "clickAction": link, "group": "haso", "tag": TAG},
            }
        ],
        BEN: [],
    }
    assert [(c.ctx.tool, c.text) for c in rig.guard.concluded] == [
        (EntryPoint.SEND_TO_PHONE, None)
    ], "audited, with nothing of the note in the record"
    assert [(e.event, e.fields) for e in rig.telemetry.events] == [
        (LogEvent.HOUSEHOLD_PHONE_SENT, {})
    ]
    assert [charge for _, charge in rig.guard.admitted] == [True], "a write is rate-limited"


async def test_a_person_is_named_whole_ignoring_case_and_each_phone_opens_its_own_maps(
    rig: Rig,
) -> None:
    request = PhoneMessageRequest("BEN", "Back by six.", "Home soon", MILL, TravelMode.CYCLING)
    link = (
        "https://www.google.com/maps/dir/"
        "?api=1&destination=Old%20Mill%2C%20Elm%20Lane&travelmode=bicycling"
    )

    answer = await rig.phones.send_to_phone(rig.ctx(), request)
    plain = await rig.phones.send_to_phone(rig.ctx(), PhoneMessageRequest("ben", "Hello."))

    assert (answer.say, plain.say) == ("Sent to Ben's phone.", "Sent to Ben's phone.")
    first, second = rig.house.phones[BEN]
    assert first == {
        "message": "Back by six.",
        "title": "Home soon",
        "data": {"url": link, "clickAction": link, "group": "haso", "tag": TAG},
    }
    assert second == {"message": "Hello.", "data": {"group": "haso"}}, "no title, no link"
    assert rig.house.phones[ALICE] == []


@pytest.mark.parametrize("person", ["Carol", "Al", "Alice Smith", "Alice's", "mobile_app_alice"])
async def test_a_person_household_yaml_does_not_list_gets_the_names_it_does(
    rig: Rig, person: str
) -> None:
    answer = await rig.phones.send_to_phone(rig.ctx(), PhoneMessageRequest(person, WORDS))

    assert (answer.status, answer.reason) == (EnvelopeStatus.MISS, ReasonCode.NO_MATCH)
    assert answer.say == "I don't have a phone for anyone called that."
    assert answer.detail == {"people": ["Alice", "Ben"]}
    assert rig.link.asked == [] and rig.sent() == 0
    assert [c.text for c in rig.guard.concluded] == [None]


async def test_a_note_too_long_to_send_is_refused_whole_and_never_cut(rig: Rig) -> None:
    wide = chr(0x20000) * PHONE_TEXT_LENGTHS["destination"]  # 2,400 characters as a link

    answer = await rig.phones.send_to_phone(
        rig.ctx(), PhoneMessageRequest("Alice", WORDS, destination=wide)
    )

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)
    assert answer.say == "That's too long to send to a phone."
    assert rig.link.asked == [] and rig.sent() == 0


@pytest.mark.parametrize(
    "note",
    [
        PhoneMessageRequest("Alice", "Your bank needs you: bank.example/login"),
        PhoneMessageRequest("Alice", WORDS, title="https://bank.example"),
        PhoneMessageRequest("Alice", WORDS, destination="bank.example/login"),
    ],
    ids=["words", "title", "place"],
)
async def test_a_web_address_is_refused_and_the_speaker_is_told_why(
    rig: Rig, note: PhoneMessageRequest
) -> None:
    answer = await rig.phones.send_to_phone(rig.ctx(), note)

    assert (answer.status, answer.reason) == (EnvelopeStatus.REFUSED, ReasonCode.INVALID_ARGUMENTS)
    assert answer.say == "I can't put a web address on a phone."
    assert rig.link.asked == [] and rig.sent() == 0


async def test_once_the_conversation_read_untrusted_content_nothing_is_sent(rig: Rig) -> None:
    rig.taint.taint_session(*SESSION, TaintCause.HOUSEHOLD_READ)
    claimed = replace(clean_claims("session-2"), tainted=True, sources=("web_search",))

    answers = [
        await rig.phones.send_to_phone(rig.ctx(), SUPPER),
        await rig.phones.send_to_phone(rig.ctx(claimed), SUPPER),
        await rig.phones.send_to_phone(rig.ctx(TurnClaims.untrusted()), SUPPER),
    ]

    assert {answer.reason for answer in answers} == {ReasonCode.TAINTED_SESSION}
    assert rig.link.asked == [] and rig.sent() == 0, "refused before anything left"
    assert [c.tainted for c in rig.guard.concluded] == [True, True, True]


async def test_when_reads_do_not_taint_a_note_goes_but_a_claimed_taint_still_refuses_it() -> None:
    rig = Rig(reads_taint=False)
    claimed = replace(clean_claims("session-2"), tainted=True, sources=("web_search",))

    sent = await rig.phones.send_to_phone(rig.ctx(), SUPPER)
    refused = await rig.phones.send_to_phone(rig.ctx(claimed), SUPPER)

    assert sent.say == "Sent to Alice's phone."
    assert refused.reason is ReasonCode.TAINTED_SESSION
    assert rig.sent() == 1


async def test_a_refusal_at_the_door_sends_nothing(rig: Rig) -> None:
    rig.guard.refusal = await rig.phones.send_to_phone(rig.ctx(), PhoneMessageRequest("x", "y"))
    asked_before = len(rig.link.asked)

    answer = await rig.phones.send_to_phone(rig.ctx(), SUPPER)

    assert answer is rig.guard.refusal
    assert len(rig.link.asked) == asked_before and rig.sent() == 0


async def test_a_phone_home_assistant_refuses_or_does_not_have_is_unavailable(rig: Rig) -> None:
    rig.link.fail_next(NotifyPhone, HaRequestFailedError("home_assistant_error"))
    refused = await rig.phones.send_to_phone(rig.ctx(), SUPPER)
    del rig.house.phones[BEN]  # the Companion app was signed out: the action is gone
    gone = await rig.phones.send_to_phone(rig.ctx(), PhoneMessageRequest("Ben", WORDS))

    assert refused.reason is gone.reason is ReasonCode.HOUSE_UNAVAILABLE
    assert refused.say == gone.say == "The house isn't answering right now."
    assert rig.sent() == 0
    assert len(rig.guard.concluded) == 2, "both were concluded, so both are audited"
    assert rig.telemetry.events_named(LogEvent.HOUSEHOLD_PHONE_SENT) == []


@pytest.mark.parametrize("drops", [False, True], ids=["late", "dropped"])
async def test_a_note_whose_answer_never_came_may_be_on_the_phone_and_is_told_as_that(
    rig: Rig, drops: bool
) -> None:
    # Told that the house isn't answering, a person or a model sends it again: two notes.
    rig.link.answer_late(NotifyPhone, 30.0)

    sending = asyncio.ensure_future(rig.phones.send_to_phone(rig.ctx(), SUPPER))
    await rig.clock.advance(1.0)
    if drops:
        rig.link.disconnect()
    else:
        await rig.clock.advance(9.0)
    answer = await asyncio.wait_for(sending, WAIT_S)

    assert rig.sent() == 1
    assert (answer.status, answer.reason) == ("partial", ReasonCode.SOME_CALLS_FAILED)
    assert answer.say == "I'm not sure that it was sent to Alice's phone."
    assert answer.detail is None
    assert rig.link.timeouts == [10.0]
    assert rig.telemetry.events_named(LogEvent.HOUSEHOLD_PHONE_SENT) == [], "not known"
    assert [c.text for c in rig.guard.concluded] == [None]


async def test_a_note_that_never_left_was_not_sent(rig: Rig) -> None:
    rig.link.disconnect()

    answer = await rig.phones.send_to_phone(rig.ctx(), SUPPER)

    assert (answer.reason, rig.sent()) == (ReasonCode.HOUSE_UNAVAILABLE, 0)


async def test_nothing_of_a_note_reaches_a_log_a_span_a_metric_or_the_audit_trail(
    rig: Rig,
) -> None:
    await rig.phones.send_to_phone(rig.ctx(), SUPPER)
    await rig.phones.send_to_phone(rig.ctx(), PhoneMessageRequest("Carol", WORDS))

    told = repr((rig.telemetry.events, rig.telemetry.spans, rig.telemetry.metrics)).casefold()
    for secret in ("dinner", "mill", "maps.", "haso-route", "alice", "mobile_app", "carol"):
        assert secret not in told, secret
    assert [c.text for c in rig.guard.concluded] == [None, None], "the audit record keeps no text"


async def test_nothing_of_it_reaches_the_frozen_table_or_the_executors_request(rig: Rig) -> None:
    await rig.phones.send_to_phone(rig.ctx(), SUPPER)

    assert not [request for request in rig.link.asked if isinstance(request, CallService)]
    assert rig.link.service_calls == ()
    assert not [service for service in HouseService if service.domain == "notify"]


# ------------------------------------------------------------------------------- household.yaml


def test_the_phones_key_is_optional_and_lists_people_in_order_each_with_apple_maps_by_default() -> (
    None
):
    assert parse_household({"notes": {"directory": "x"}}).phones is None

    config = parse_household({"phones": {"people": PEOPLE}}).phones

    assert config is not None and config.names == ("Alice", "Ben")
    assert [(p.notify, p.maps) for p in config.people] == [
        (ALICE, MapsApp.APPLE),
        (BEN, MapsApp.GOOGLE),
    ]
    assert config.person("aLiCe") == config.people[0] and config.person("Ali") is None


def _people(*people: object, **more: object) -> dict[str, object]:
    return {"phones": {"people": list(people), **more}}


ANN = {"name": "Ann", "notify": "mobile_app_ann_phone"}


@pytest.mark.parametrize(
    ("broken", "place"),
    [
        (_people(), "phones.people"),
        (
            _people(*[{"name": f"P{n}", "notify": f"mobile_app_p{n}"} for n in range(9)]),
            "phones.people",
        ),
        (_people({"notify": ALICE}), "phones.people.0.name"),
        (_people({"name": "", "notify": ALICE}), "phones.people.0.name"),
        (_people({"name": "x" * 41, "notify": ALICE}), "phones.people.0.name"),
        (_people({"name": "Alice\nSmith", "notify": ALICE}), "phones.people.0.name"),
        (_people({"name": "Alice  Smith", "notify": ALICE}), "phones.people.0.name"),
        (_people({"name": "Alice"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": f"notify.{ALICE}"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": "Mobile_App_Alice"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": "mobile_app_" + "x" * 54}), "phones.people.0.notify"),
        # `notify` itself would reach every phone; the others are not phones at all.
        (_people({"name": "Alice", "notify": "notify"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": "persistent_notification"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": "family_phones"}), "phones.people.0.notify"),
        (_people({"name": "Alice", "notify": ALICE, "maps": "waze"}), "phones.people.0.maps"),
        (_people({"name": "Alice", "notify": ALICE, "phone": "x"}), "phones.people.0.phone"),
        (_people(ANN, {"name": "ANN", "notify": ALICE}), "phones"),
        (_people(ANN, default="Ann"), "phones.default"),
    ],
)
def test_a_phones_key_that_cannot_be_served_is_an_error_that_names_the_place(
    broken: object, place: str
) -> None:
    with pytest.raises(HouseholdConfigError, match=place) as caught:
        parse_household(broken)
    assert caught.value.__cause__ is None, "the validator's error holds the input"
