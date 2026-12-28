"""`PhoneHa`: a push to a phone household.yaml names, and to nothing else.

A notify action is a service call, so this is where a wider door would open. The facade takes WHICH
phone, by an action household.yaml lists, and a push the domain built; it sends nothing else.
"""

from __future__ import annotations

import inspect

import pytest

from haso_house.domain import CallService, InvalidValueError, NotifyPhone, PhonePush
from haso_house.ha import PhoneHa
from haso_house.ports import HaRequestFailedError, HouseUnavailableError
from tests.ha_facades.voice_rig import VoiceRig, voice_rig

ALICE = "mobile_app_alice_phone"
NOTE = PhonePush("Dinner is at seven.")


def _rig() -> tuple[VoiceRig, PhoneHa]:
    rig = voice_rig()
    rig.house.phones[ALICE] = []
    return rig, PhoneHa(rig.link, [ALICE, "mobile_app_ben_phone"])


def test_the_facade_offers_a_look_and_one_call_that_takes_a_listed_action_and_a_push() -> None:
    public = {name for name, _ in inspect.getmembers(PhoneHa) if not name.startswith("_")}

    assert {
        name: list(inspect.signature(getattr(PhoneHa, name)).parameters) for name in public
    } == {"check": ["self"], "send": ["self", "action", "push"]}


def test_the_look_sends_nothing_and_raises_while_there_is_no_connection() -> None:
    rig, phones = _rig()

    phones.check()
    rig.link.disconnect()

    with pytest.raises(HouseUnavailableError):
        phones.check()
    assert rig.link.asked == []


async def test_it_sends_one_push_to_the_listed_phone_and_changes_no_state() -> None:
    rig, phones = _rig()
    before = rig.house.states()

    await phones.send(ALICE, NOTE)

    assert rig.link.asked == [NotifyPhone(ALICE, NOTE)]
    assert rig.link.timeouts == [10.0]
    assert rig.house.phones[ALICE] == [
        {"message": "Dinner is at seven.", "data": {"group": "haso"}}
    ]
    assert not [request for request in rig.link.asked if isinstance(request, CallService)]
    assert rig.link.service_calls == () and rig.house.states() == before


async def test_an_action_household_yaml_does_not_list_is_refused_before_anything_is_asked() -> None:
    rig, phones = _rig()

    with pytest.raises(InvalidValueError, match="not a phone household"):
        await phones.send("mobile_app_carol_phone", NOTE)

    assert rig.link.asked == []


async def test_an_action_home_assistant_does_not_have_is_its_refusal() -> None:
    rig, phones = _rig()  # Ben is listed, but the house has no such phone

    with pytest.raises(HaRequestFailedError) as refused:
        await phones.send("mobile_app_ben_phone", NOTE)

    assert refused.value.code == "not_found"
    assert rig.house.phones == {ALICE: []}
