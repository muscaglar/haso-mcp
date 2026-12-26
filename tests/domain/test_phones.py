"""A note to a phone: the link the SERVER writes, and a push that can carry nothing else.

A model names a person, words and a place. What reaches the phone is the words, a title, and at
most one link: https, to the directions of Apple Maps or Google Maps, with the place percent-encoded
so it cannot add a parameter, and never a start.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qsl, urlsplit

import pytest

from haso_house.domain import (
    PHONE_TEXT_LENGTHS,
    InvalidValueError,
    MapsApp,
    NotifyPhone,
    PhoneMessageRequest,
    PhonePush,
    TravelMode,
    phone_push,
)

MILL = "Old Mill, Elm Lane"
MILL_TAG = "haso-route-d50bf37d52b6"
APPLE_LINK = "https://maps.apple.com/directions?destination=Old%20Mill%2C%20Elm%20Lane"
GOOGLE_LINK = "https://www.google.com/maps/dir/?api=1&destination=Old%20Mill%2C%20Elm%20Lane"


def _push(maps: MapsApp = MapsApp.APPLE, **changes: object) -> PhonePush:
    fields: dict[str, object] = {"person": "Alice", "text": "Dinner is at seven.", **changes}
    push = phone_push(maps, PhoneMessageRequest(**fields))  # type: ignore[arg-type]
    assert push is not None
    return push


def test_a_note_without_a_place_is_its_words_and_its_group_and_nothing_else() -> None:
    push = _push()

    assert push == PhonePush("Dinner is at seven.")
    assert push.data == {"group": "haso"}
    assert _push(title="Supper").title == "Supper"


@pytest.mark.parametrize(
    ("maps", "link"), [(MapsApp.APPLE, APPLE_LINK), (MapsApp.GOOGLE, GOOGLE_LINK)]
)
def test_a_place_becomes_the_one_link_its_maps_app_opens_with_a_tag_and_a_title(
    maps: MapsApp, link: str
) -> None:
    push = _push(maps, destination=MILL)

    assert push == PhonePush("Dinner is at seven.", MILL, link, MILL_TAG)
    # A tap opens `url` on iOS and `clickAction` on Android: the same link, the server's own.
    assert push.data == {"url": link, "clickAction": link, "group": "haso", "tag": MILL_TAG}
    assert _push(maps, destination=MILL, title="Supper").title == "Supper", "the caller's first"


@pytest.mark.parametrize(
    ("mode", "apple", "google"),
    [
        (TravelMode.DRIVING, "&mode=driving", "&travelmode=driving"),
        (TravelMode.WALKING, "&mode=walking", "&travelmode=walking"),
        (TravelMode.TRANSIT, "&mode=transit", "&travelmode=transit"),
        (TravelMode.CYCLING, "&mode=cycling", "&travelmode=bicycling"),
    ],
)
def test_each_travel_mode_is_written_in_the_words_of_each_maps_app(
    mode: TravelMode, apple: str, google: str
) -> None:
    assert _push(MapsApp.APPLE, destination=MILL, mode=mode).link == APPLE_LINK + apple
    assert _push(MapsApp.GOOGLE, destination=MILL, mode=mode).link == GOOGLE_LINK + google


@pytest.mark.parametrize("maps", list(MapsApp))
@pytest.mark.parametrize(
    "place",
    [
        "Elm Lane&origin=Somewhere Else",
        "Elm Lane#saddr=Somewhere Else",
        "Mill?waypoints=Somewhere|Else",
        "10/12 Elm Lane; café + bar = 50% off",
        "Gare du Nord, Paris 北駅",
        "Mill/?destination=Barn",
    ],
)
def test_whatever_a_place_holds_it_is_one_destination_and_never_a_start(
    maps: MapsApp, place: str
) -> None:
    link = _push(maps, destination=place).link
    assert link is not None

    parts = urlsplit(link)
    query = parse_qsl(parts.query, keep_blank_values=True)
    assert (parts.scheme, parts.fragment) == ("https", "")
    assert parts.netloc in {"maps.apple.com", "www.google.com"}
    assert ("destination", place) in query, "decoded, it is the place exactly as said"
    assert [key for key, _ in query] == (
        ["api", "destination"] if "google" in link else ["destination"]
    )
    assert " " not in link and "+" not in link, "a space is %20, so a plus is never a space"


def test_the_tag_is_the_place_hashed_ignoring_case_so_a_second_note_replaces_the_first() -> None:
    expected = "haso-route-" + hashlib.sha256(MILL.lower().encode()).hexdigest()[:12]

    assert expected == MILL_TAG
    assert _push(destination=MILL.upper()).tag == MILL_TAG
    assert _push(destination="Elm Lane").tag != MILL_TAG


WIDE = chr(0x20000)
"""A character of four bytes in UTF-8: twelve characters of a link once percent-encoded."""


def test_a_place_too_long_for_a_link_is_refused_whole_and_never_cut() -> None:
    # 200 characters of four bytes each are 800 bytes, 2,400 characters once percent-encoded.
    far = WIDE * PHONE_TEXT_LENGTHS["destination"]

    assert phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", "Go.", destination=far)) is None
    assert phone_push(MapsApp.GOOGLE, PhoneMessageRequest("Alice", "Go.", destination=far)) is None
    near = "é" * PHONE_TEXT_LENGTHS["destination"]  # 1,200 characters: it fits
    assert phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", "Go.", destination=near))


def test_a_note_of_3500_bytes_or_more_is_refused_whole() -> None:
    # The longest words and title (1,840 bytes) and a link to a place of 100 three-byte
    # characters (946 characters, sent twice) are over 3,700 bytes in all.
    words, title = (WIDE * PHONE_TEXT_LENGTHS[key] for key in ("text", "title"))
    place = "€" * 100
    link = "https://maps.apple.com/directions?destination=" + "%E2%82%AC" * len(place)

    assert phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", words, title, place)) is None
    assert phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", words, title)) is not None
    assert phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", "Go.", title, place))
    too_big = PhonePush(words, title, link, MILL_TAG)
    assert too_big.size == 1600 + 240 + len(json.dumps(too_big.data, separators=(",", ":")))
    with pytest.raises(InvalidValueError, match="under 3500 bytes"):
        NotifyPhone("mobile_app_alice_phone", too_big)


def _words(size: int) -> str:
    """Words of exactly `size` bytes of UTF-8: four-byte characters, then one-byte letters."""
    wide, narrow = divmod(size, 4)
    return WIDE * wide + "x" * narrow


def test_a_push_of_3499_bytes_is_sent_and_one_of_3500_is_refused_whole() -> None:
    # Without a title the place is the title: 200 two-byte characters, 400 bytes. Its link, of
    # 1,246 characters, goes twice. The words make up the rest, to the byte.
    place = "é" * PHONE_TEXT_LENGTHS["destination"]
    link = "https://maps.apple.com/directions?destination=" + "%C3%A9" * len(place)
    tag = "haso-route-" + hashlib.sha256(place.encode()).hexdigest()[:12]
    data = {"url": link, "clickAction": link, "group": "haso", "tag": tag}
    rest = len(place.encode()) + len(json.dumps(data, separators=(",", ":")))

    fits = phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", _words(3499 - rest), None, place))
    over = phone_push(MapsApp.APPLE, PhoneMessageRequest("Alice", _words(3500 - rest), None, place))

    assert fits is not None and (fits.size, fits.title, fits.data) == (3499, place, data)
    assert over is None, "3,500 bytes is not under 3,500"
    assert NotifyPhone("mobile_app_alice_phone", fits).push is fits
    one_more = PhonePush(fits.message + "x", fits.title, fits.link, fits.tag)
    assert one_more.size == 3500
    with pytest.raises(InvalidValueError, match="under 3500 bytes"):
        NotifyPhone("mobile_app_alice_phone", one_more)


def test_a_link_of_2048_characters_may_leave_and_one_of_2049_may_not() -> None:
    # Sent twice, a link this long never fits under 3,500 bytes, so the push's own check is the
    # one place its limit shows.
    longest = APPLE_LINK + "x" * (2048 - len(APPLE_LINK))

    assert PhonePush("Go.", None, longest, MILL_TAG).link == longest
    with pytest.raises(InvalidValueError, match="no link but directions"):
        PhonePush("Go.", None, longest + "x", MILL_TAG)


@pytest.mark.parametrize(
    "link",
    [
        "http://maps.apple.com/directions?destination=Mill",
        "https://maps.apple.com.evil.example/directions?destination=Mill",
        "https://evil.example/directions?destination=Mill",
        "https://alice@maps.apple.com/directions?destination=Mill",
        "https://maps.apple.com:8443/directions?destination=Mill",
        "https://MAPS.apple.com/directions?destination=Mill",
        "https://maps.apple.com/place?destination=Mill",
        "https://www.google.com/url?q=https://evil.example/",
        "https://www.google.com/maps/dir/?api=1&destination=Mill#evil",
        "https://maps.apple.com/directions?destination=Old Mill",
        "https://maps.apple.com/directions?destination=Mill\n",
        "https://[maps.apple.com/directions?destination=Mill",
        "javascript:alert(1)",
        "https://maps.apple.com/directions?destination=" + "x" * 2048,
    ],
)
def test_a_push_carries_no_link_but_directions_to_one_of_the_two_maps_apps(link: str) -> None:
    with pytest.raises(InvalidValueError, match="no link but directions"):
        PhonePush("Dinner is at seven.", "Supper", link, MILL_TAG)


def test_a_link_comes_with_its_tag_and_a_tag_is_only_ever_a_routes() -> None:
    with pytest.raises(InvalidValueError, match="goes with its tag"):
        PhonePush("Go.", link=APPLE_LINK)
    with pytest.raises(InvalidValueError, match="goes with its tag"):
        PhonePush("Go.", tag=MILL_TAG)
    for tag in ("haso-route-D50BF37D52B6", "haso-route-d50bf37d52b", "clear_notification"):
        with pytest.raises(InvalidValueError, match="a route's tag"):
            PhonePush("Go.", link=APPLE_LINK, tag=tag)


@pytest.mark.parametrize(
    "text",
    [
        "clear_notification",
        "request_location_update",
        "command_volume_level now",
        "TTS",
        "tts hello there",
        "remove_channel",
    ],
)
def test_a_note_that_begins_with_a_word_the_phone_takes_as_a_command_is_refused(text: str) -> None:
    # The Android Companion app reads such a message as an order to the phone, not as a note.
    with pytest.raises(InvalidValueError, match="command"):
        PhoneMessageRequest("Alice", text)
    with pytest.raises(InvalidValueError, match="no command"):
        PhonePush(text)


@pytest.mark.parametrize("text", ["Tea at 4; ask Ben_s mum", "TTSing is a word now?", "Ttsk."])
def test_a_command_word_later_in_a_note_or_inside_a_longer_word_is_just_words(text: str) -> None:
    assert PhoneMessageRequest("Alice", text).text == text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("person", ""),
        ("person", "x" * 41),
        ("text", ""),
        ("text", "x" * 401),
        ("text", "two\nlines"),
        ("text", "double  space"),
        ("title", "x" * 61),
        ("title", chr(0x202E) + "evil"),  # a direction override
        ("destination", "x" * 201),
        ("destination", " Old Mill"),
    ],
)
def test_every_text_of_a_request_is_one_printable_line_of_its_length(
    field: str, value: str
) -> None:
    fields: dict[str, object] = {"person": "Alice", "text": "Dinner is at seven.", field: value}

    with pytest.raises(InvalidValueError, match=f"{field} must be one printable line"):
        PhoneMessageRequest(**fields)  # type: ignore[arg-type]


def test_a_travel_mode_goes_with_a_place_only() -> None:
    with pytest.raises(InvalidValueError, match="mode goes with a destination only"):
        PhoneMessageRequest("Alice", "Walk over.", mode=TravelMode.WALKING)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("text", "{{ states('lock.front_door') }}"),
        ("text", "Back soon {% for x in range(9) %}{% endfor %}"),
        ("title", "Supper {# a comment #}"),
        ("destination", "{{ states.lock | list }}"),
    ],
)
def test_a_text_that_opens_a_template_is_refused_since_an_older_home_assistant_renders_it(
    field: str, value: str
) -> None:
    # Before 2024.10 a notify action rendered its message and title: a template there could read
    # any entity, past the scopes and the NEVER list, or loop until Home Assistant stalled.
    fields: dict[str, object] = {"person": "Alice", "text": "Dinner is at seven.", field: value}

    with pytest.raises(InvalidValueError, match=f"{field} must not open a template"):
        PhoneMessageRequest(**fields)  # type: ignore[arg-type]


_COUNTRIES = (
    "\u092d\u093e\u0930\u0924",  # India, as a domain in Hindi, Bengali, Punjabi, Gujarati, Telugu
    "\u09ad\u09be\u09b0\u09a4",
    "\u0a2d\u0a3e\u0a30\u0a24",
    "\u0aad\u0abe\u0ab0\u0aa4",
    "\u0c2d\u0c3e\u0c30\u0c24\u0c4d",
    "\u0dbd\u0d82\u0d9a\u0dcf",  # and Sri Lanka, in Sinhala and in Tamil
    "\u0b87\u0bb2\u0b99\u0bcd\u0b95\u0bc8",
)


@pytest.mark.parametrize(
    "said",
    [
        "Read http://x.example",
        "Read x.example/p today",
        "HTTPS://X",
        "intent://pay#Intent;end",
        "Go to www. bank",
        "Log in at bank.co.",
        "Log in at bank\N{FULLWIDTH FULL STOP}example",
        "Log in at bank\N{IDEOGRAPHIC FULL STOP}example",
        "Log in at bank.xn--p1ai",
        "Log in at b\u00fccher.\u0440\u0444",
        "Write to ben@bank.example",
        "Open 192.0.2.7/login",
        "\uff48\uff54\uff54\uff50\uff1a//x",
        # Drawn as "bank.example" to the letter, and a browser that is handed it leaves them out.
        "Log in at bank.\N{VARIATION SELECTOR-16}example",
        "Log in at bank.e\N{COMBINING GRAPHEME JOINER}x\N{VARIATION SELECTOR-1}ample",
        "Log in at bank.\N{MONGOLIAN FREE VARIATION SELECTOR ONE}example",
        # Domains that exist, in scripts that write a vowel as a mark on the letter before it.
        *(f"Log in at bank.{country}/login" for country in _COUNTRIES),
        "Log in at bank\N{IDEOGRAPHIC FULL STOP}\u092d\u093e\u0930\u0924",
        "\u043f\u0440\u0438\u043c\u0435\u0440\N{IDEOGRAPHIC FULL STOP}\u0440\u0444",
    ],
)
@pytest.mark.parametrize("field", ["text", "title", "destination"])
def test_a_web_address_a_model_wrote_is_found_in_every_text_that_is_shown(
    field: str, said: str
) -> None:
    # A place stands in for the title, and a phone makes a bare domain name a link to tap.
    fields: dict[str, object] = {"person": "Alice", "text": "Dinner is at seven.", field: said}

    assert PhoneMessageRequest(**fields).holds_web_address  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "said",
    [
        "The train is at 20:15, or at 8.30pm.",
        "It costs 3.50, not 10.000.",
        "Get e.g. milk, i.e. the U.H.T. sort.",
        "Meet me at St. Mary's/the mill. Bring tea.",
        "Wait...what? Well...",
        "Version 1.2.3 and flat 2.B",
        "\u6674\u308c\u3067\u3059\u3002\u51fa\u304b\u3051\u307e\u3059",  # two sentences
        "\u5230\u5bb6\u4e86\u3002\u6211\u4e70\u5976",  # and two in Chinese
        "\u7740\u3044\u305f\u3002\u30d0\u30b9\u3067\u5e30\u308b",  # the second begins in katakana
        # Hindi: "Dinner at 8.30. Bring milk."
        "\u0916\u093e\u0928\u093e 8.30. \u0926\u0942\u0927 \u0932\u093e\u0928\u093e\u0964",
    ],
)
def test_an_ordinary_note_holds_no_web_address(said: str) -> None:
    assert not PhoneMessageRequest("Alice", said, said[:60], said).holds_web_address
    assert PhonePush(said, said).title == said


def test_a_push_shows_no_web_address_whoever_built_it() -> None:
    for message, title in (("See x.example/p", None), ("Go.", "https://x.example")):
        with pytest.raises(InvalidValueError, match="no web address"):
            PhonePush(message, title)


def test_a_push_opens_no_template_but_a_lone_brace_is_just_words() -> None:
    for message, title in (("{{ states('lock.front_door') }}", None), ("Go.", "{% if 1 %}")):
        with pytest.raises(InvalidValueError, match="open no template"):
            PhonePush(message, title)

    braces = PhoneMessageRequest("Alice", "Flat {B} at 7.", "Set { 1 }", "Flat {2}, Elm Lane")
    assert _push(text=braces.text, title=braces.title).message == "Flat {B} at 7."
    assert _push(destination="Flat {2}, Elm Lane").link == (
        "https://maps.apple.com/directions?destination=Flat%20%7B2%7D%2C%20Elm%20Lane"
    )


@pytest.mark.parametrize(
    ("title", "error"), [("", "title is one printable line"), ("x" * 201, "title is one")]
)
def test_a_pushs_title_is_one_line_of_at_most_the_longest_place(title: str, error: str) -> None:
    with pytest.raises(InvalidValueError, match=error):
        PhonePush("Go.", title)


@pytest.mark.parametrize(
    "action",
    [
        "",
        "notify",  # the Companion app's action without a target: EVERY phone it registered
        "persistent_notification",
        "send_message",
        "family_phones",  # a notify group: several phones
        "mobile_app_",
        "Mobile_App_Alice",
        "mobile-app-alice",
        "notify.mobile_app_alice",
        "mobile_app_alice phone",
        "mobile_app_" + "x" * 54,  # 65 characters
    ],
)
def test_a_notify_action_is_one_companion_app_phones_and_never_notify_itself(action: str) -> None:
    with pytest.raises(InvalidValueError, match="a notify action is one phone's"):
        NotifyPhone(action, PhonePush("Go."))


@pytest.mark.parametrize(
    "action", ["mobile_app_alice_phone", "mobile_app_7", "mobile_app_" + "x" * 53]
)
def test_a_phones_action_is_mobile_app_and_its_device_in_64_characters_at_most(action: str) -> None:
    assert NotifyPhone(action, PhonePush("Go.")).action == action
