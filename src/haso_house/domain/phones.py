"""A note to a phone: what `send_to_phone` may say, the ONE link it may carry, and the push.

The server writes every link itself, from a destination and a travel mode, and checks what it
wrote before it leaves; a caller never hands over a URL, Companion app data or an action. A push
derives its Companion app `data` from its own fields, so nothing else can ride along.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from urllib.parse import quote, urlencode, urlsplit

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.household import printable_line
from haso_house.domain.phrases import as_drawn

PHONE_TEXT_LENGTHS: Mapping[str, int] = MappingProxyType(
    {"person": 40, "text": 400, "title": 60, "destination": 200}
)
"""The four texts of `send_to_phone`, each ONE printable line, and the most characters of each."""
NOTIFY_ACTION_PATTERN = r"^mobile_app_[a-z0-9_]{1,53}$"
"""A phone's notify action as household.yaml names it, without `notify.`: the Companion app's
`mobile_app_<device>`, 64 characters at most. Never `notify` itself, which reaches EVERY phone the
Companion app registered, and never another notifier (mail, a chat, a speaker): none is a phone."""
MAX_LINK_LENGTH = 2048
MAX_PUSH_BYTES = 3500
"""A push must stay UNDER this: the UTF-8 of its message, its title and its `data` as compact JSON.
Apple's push service takes 4 KB in all, and Home Assistant's relay wraps the push in its own."""
PUSH_GROUP = "haso"
ROUTE_TAG_PREFIX = "haso-route-"
_TAG = re.compile(r"haso-route-[0-9a-f]{12}")
_VISIBLE_ASCII = re.compile(r"[!-~]+")
"""What a link written by `urlencode` is made of: no space, no control, nothing beyond ASCII."""
_TAG_DIGITS = 12
_MAX_TITLE = max(PHONE_TEXT_LENGTHS["title"], PHONE_TEXT_LENGTHS["destination"])
"""A push's title is the caller's title or, without one, the destination."""
_SPEAKS = "tts"
"""The one Companion app command word without an underscore: on Android it speaks, not shows."""
_TEMPLATE = re.compile(r"\{[{%#]")
"""How a Jinja template opens: `{{`, `{%` or `{#`. A Home Assistant before 2024.10 renders a notify
action's message and title as a template, which reads any entity's state, past this server's scopes
and its NEVER list, and can stall Home Assistant in a loop. No note needs one."""
_CHINESE_OR_JAPANESE = (
    "\u3005-\u312f\u31a0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\U0001aff0-\U0001b16f\U00020000-\U0003ffff"
)
"""The characters of both, as ranges of a character class: Chinese ones, kana and bopomofo."""
_WEB_ADDRESS = re.compile(
    r"[a-z][a-z0-9+.-]*://"  # any scheme
    r"|\bwww\."
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"  # a machine by its number
    r"|[^\s.]\.(?:[^\W\d_]{2,}|xn--)"  # a domain name: letters right behind a full stop
    "|[^\\s\N{IDEOGRAPHIC FULL STOP}]\N{IDEOGRAPHIC FULL STOP}"
    rf"(?:[^\W\d_{_CHINESE_OR_JAPANESE}]{{2,}}|xn--)",
    re.IGNORECASE,
)
"""What a phone or a person takes for a web address. "3.50", "8.30pm", "e.g. milk" and "St. Mary"
are none; "St.Mary" is taken for one, since nothing tells it from a name such as that. A browser
reads the full stop of Chinese and Japanese as a dot too: with letters of their own behind it, it
ends a sentence, and with any others it is taken for a dot."""
_SENT_TEXTS = ("text", "title", "destination")
"""The texts of a request that reach Home Assistant: the message, and the title or its stand-in."""


class MapsApp(StrEnum):
    """Which maps app a note's link opens: household.yaml's `maps`, per person."""

    APPLE = "apple"
    GOOGLE = "google"


class TravelMode(StrEnum):
    """How the person means to get there; a link without one leaves it to the maps app."""

    DRIVING = "driving"
    WALKING = "walking"
    TRANSIT = "transit"
    CYCLING = "cycling"


@dataclass(frozen=True, slots=True)
class _Maps:
    """Where one maps app's directions live, and how its links say what they say."""

    host: str
    path: str
    fixed: tuple[tuple[str, str], ...]
    mode_key: str
    cycling: str


_MAPS: Mapping[MapsApp, _Maps] = MappingProxyType(
    {
        MapsApp.APPLE: _Maps("maps.apple.com", "/directions", (), "mode", "cycling"),
        MapsApp.GOOGLE: _Maps(
            "www.google.com", "/maps/dir/", (("api", "1"),), "travelmode", "bicycling"
        ),
    }
)
_PLACES = frozenset((maps.host, maps.path) for maps in _MAPS.values())


def _is_line(text: str, most: int) -> bool:
    return text == printable_line(text) and 0 < len(text) <= most


def _is_command(text: str) -> bool:
    """Whether the Companion app would take `text` as a command rather than show it.

    Its command words (`request_location_update`, `clear_notification`, `command_*`) all hold an
    underscore, but for `TTS`. The FIRST word is judged, so a sentence that merely begins with one
    is refused too: a note can always be worded otherwise.
    """
    first = text.split(maxsplit=1)[:1]
    return any("_" in word or word.casefold() == _SPEAKS for word in first)


def _opens_template(text: str | None) -> bool:
    return text is not None and _TEMPLATE.search(text) is not None


def _holds_web_address(text: str | None) -> bool:
    """Whether `text` holds a link or a domain name.

    Read as a person sees it and a browser takes it: full-width letters and dots as plain ones,
    and nothing in between that is not drawn. Marks are left out: many scripts write a vowel as a
    mark on the letter before it, and "India" as a domain name would look like single letters.
    """
    if text is None:
        return False
    plain = unicodedata.normalize("NFKC", as_drawn(text))
    letters = "".join(char for char in plain if not unicodedata.category(char).startswith("M"))
    return _WEB_ADDRESS.search(letters) is not None


def _is_allowed_link(link: str) -> bool:
    """Whether `link` may leave: https, to the directions of one of the two maps apps, not long.

    The host is compared WHOLE, port and user included, and so is the path: no other page of the
    same host (google.com/url forwards anywhere), and no fragment.
    """
    if len(link) > MAX_LINK_LENGTH or _VISIBLE_ASCII.fullmatch(link) is None:
        return False
    try:
        parts = urlsplit(link)
    except ValueError:  # a bracket that opens no address, for one
        return False
    return parts.scheme == "https" and (parts.netloc, parts.path) in _PLACES and not parts.fragment


def _directions_link(maps: MapsApp, destination: str, mode: TravelMode | None = None) -> str | None:
    """Directions to `destination` in `maps`, from wherever the phone is; None when too long.

    Every character but a letter, a digit and `-._~` is percent-encoded as UTF-8 (a space is
    `%20`, never `+`), so a destination cannot add a parameter: no start, no second stop.
    """
    app = _MAPS[maps]
    query = [*app.fixed, ("destination", destination)]
    if mode is not None:
        query.append((app.mode_key, app.cycling if mode is TravelMode.CYCLING else mode.value))
    link = f"https://{app.host}{app.path}?{urlencode(query, quote_via=quote)}"
    return link if _is_allowed_link(link) else None


def _route_tag(destination: str) -> str:
    """The Companion app `tag` of a note to `destination`: a second one replaces the first."""
    digest = hashlib.sha256(destination.lower().encode()).hexdigest()
    return f"{ROUTE_TAG_PREFIX}{digest[:_TAG_DIGITS]}"


@dataclass(frozen=True, slots=True)
class PhoneMessageRequest:
    """The arguments of `send_to_phone`: whom, the words, and where a link should lead.

    Clean each text with `printable_line` first. Which person `person` names is the use case's
    question; `mode` goes with a `destination` only.

    Raises:
        InvalidValueError: A text that is not one printable line of its length, a text the
            Companion app would take as a command, a text sent on that opens a template, or a
            mode without a destination.
    """

    person: str
    text: str
    title: str | None = None
    destination: str | None = None
    mode: TravelMode | None = None

    def __post_init__(self) -> None:
        texts = {
            "person": self.person,
            "text": self.text,
            "title": self.title,
            "destination": self.destination,
        }
        for key, value in texts.items():
            most = PHONE_TEXT_LENGTHS[key]
            if value is not None and not _is_line(value, most):
                raise InvalidValueError(
                    f"{key} must be one printable line of 1 to {most} characters"
                )
        if _is_command(self.text):
            raise InvalidValueError("text must not begin with a word the phone takes as a command")
        for key in _SENT_TEXTS:
            if _opens_template(texts[key]):
                raise InvalidValueError(f"{key} must not open a template with {{{{, {{% or {{#")
        if self.mode is not None and self.destination is None:
            raise InvalidValueError("mode goes with a destination only")

    @property
    def holds_web_address(self) -> bool:
        """Whether a text that would be shown holds one: a model may have it from a stranger.

        The destination counts, because it stands in for a title that is not given.
        """
        return any(map(_holds_web_address, (self.text, self.title, self.destination)))


@dataclass(frozen=True, slots=True)
class PhonePush:
    """What one note puts on a phone: words, a title, and at most ONE link the server wrote.

    `data` is derived, never given: the group and, with a link, its `tag` and the link itself,
    as `url` and as `clickAction`. There is no field for anything else, so no `push`,
    `apns_headers`, `actions`, `action_data`, `shortcut` or `command` can ride along. Whether it
    is small enough to send is `NotifyPhone`'s.

    Raises:
        InvalidValueError: A message or title that is not one printable line of its length, a
            message the Companion app would take as a command, a message or title that opens a
            template or holds a web address, a link that is not directions to one of the two maps
            apps, or a link without its tag (or a tag without its link).
    """

    message: str
    title: str | None = None
    link: str | None = None
    tag: str | None = None

    def __post_init__(self) -> None:
        if not _is_line(self.message, PHONE_TEXT_LENGTHS["text"]) or _is_command(self.message):
            raise InvalidValueError("a push's message is one printable line, and no command")
        if self.title is not None and not _is_line(self.title, _MAX_TITLE):
            raise InvalidValueError("a push's title is one printable line of limited length")
        if _opens_template(self.message) or _opens_template(self.title):
            raise InvalidValueError("a push's message and title open no template")
        if _holds_web_address(self.message) or _holds_web_address(self.title):
            raise InvalidValueError("a push's message and title hold no web address")
        if (self.link is None) != (self.tag is None):
            raise InvalidValueError("a link goes with its tag, and a tag with its link")
        if self.link is not None and not _is_allowed_link(self.link):
            raise InvalidValueError("a push carries no link but directions this server wrote")
        if self.tag is not None and _TAG.fullmatch(self.tag) is None:
            raise InvalidValueError("a push's tag is a route's tag")

    @property
    def data(self) -> dict[str, str]:
        """The Companion app's `data`: the group and, with a link, the link and its `tag`.

        The link goes in twice, because a tap opens `url` in the app for iOS and `clickAction` in
        the app for Android, and each reads only its own key. Both are the one link written here.
        """
        if self.link is None or self.tag is None:
            return {"group": PUSH_GROUP}
        return {"url": self.link, "clickAction": self.link, "group": PUSH_GROUP, "tag": self.tag}

    @property
    def size(self) -> int:
        """The bytes it takes: the UTF-8 of the message, the title and `data` as compact JSON."""
        data = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        return sum(len(part.encode()) for part in (self.message, self.title or "", data))


def phone_push(maps: MapsApp, request: PhoneMessageRequest) -> PhonePush | None:
    """The push `request` puts on a phone whose maps app is `maps`; None when it is too long.

    Too long: a link of more than `MAX_LINK_LENGTH` characters, or a push of `MAX_PUSH_BYTES` or
    more. Nothing is ever cut: a cut note says something its sender did not. The title is the
    request's, else the destination, else there is none.
    """
    place = request.destination
    if place is None:
        push = PhonePush(request.text, request.title)
    else:
        link = _directions_link(maps, place, request.mode)
        if link is None:
            return None
        push = PhonePush(request.text, request.title or place, link, _route_tag(place))
    return push if push.size < MAX_PUSH_BYTES else None
