"""A note to a phone on the wire: the legacy per-phone action, and nothing a caller wrote but words.

UNVERIFIED against a real Home Assistant and a real Companion app. What is assumed: the action
`notify.<name>` the Companion app registers for a phone takes `message`, `title` and `data`, and in
`data` the link a tap opens (`url` on iOS, `clickAction` on Android), a `group` and a `tag`, as its
documentation says.
"""

from __future__ import annotations

import pytest

from haso_house.domain import FetchNotifyActions, HaRequestKind, JsonValue, NotifyPhone, PhonePush
from haso_house.ha.commands import HaDecodeError, decode, encode

LINK = "https://maps.apple.com/directions?destination=Old%20Mill%2C%20Elm%20Lane&mode=walking"
TAG = "haso-route-d50bf37d52b6"


def test_a_note_is_one_call_of_the_phones_own_action_with_no_target() -> None:
    (frame,) = encode(NotifyPhone("mobile_app_alice_phone", PhonePush("Dinner is at seven.")))

    assert frame == {
        "type": "call_service",
        "domain": "notify",
        "service": "mobile_app_alice_phone",
        "service_data": {"message": "Dinner is at seven.", "data": {"group": "haso"}},
    }
    assert NotifyPhone.kind is HaRequestKind.NOTIFY_PHONE


def test_directions_add_the_title_the_link_for_both_apps_and_its_tag_and_no_other_key() -> None:
    push = PhonePush("Dinner is at seven.", "Old Mill, Elm Lane", LINK, TAG)

    (frame,) = encode(NotifyPhone("mobile_app_alice_phone", push))

    assert frame["service_data"] == {
        "message": "Dinner is at seven.",
        "title": "Old Mill, Elm Lane",
        "data": {"url": LINK, "clickAction": LINK, "group": "haso", "tag": TAG},
    }
    assert set(frame) == {"type", "domain", "service", "service_data"}, "no target, no response"


def test_a_note_has_no_reply_to_read() -> None:
    sent = NotifyPhone("mobile_app_alice_phone", PhonePush("Dinner is at seven."))

    assert decode(sent, [{"context": {"id": "01J"}}]) is None
    assert decode(sent, [None]) is None


def test_the_phones_there_are_is_read_with_one_frame_that_names_nothing_and_calls_nothing() -> None:
    (frame,) = encode(FetchNotifyActions())

    assert frame == {"type": "get_services"}
    assert FetchNotifyActions.kind is HaRequestKind.NOTIFY_ACTIONS


@pytest.mark.parametrize(
    ("reply", "names"),
    [
        (
            {
                "light": {"turn_on": {"name": "Turn on"}},
                "notify": {"mobile_app_alice_phone": {"fields": {}}, "send_message": {}},
            },
            {"mobile_app_alice_phone", "send_message"},
        ),
        ({"light": {"turn_on": {}}}, set[str]()),  # a house with nothing to notify
    ],
)
def test_of_every_action_of_the_house_only_the_names_under_notify_are_kept(
    reply: JsonValue, names: set[str]
) -> None:
    assert decode(FetchNotifyActions(), [reply]) == names


@pytest.mark.parametrize("reply", [None, [], {"notify": ["mobile_app_alice_phone"]}])
def test_a_list_of_actions_of_another_shape_is_loud(reply: JsonValue) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchNotifyActions(), [reply])
