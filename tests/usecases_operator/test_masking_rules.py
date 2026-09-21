"""The masking rules: what each one hides, what all of them leave alone, and what they cost.

Every rule has at least one case here that no other rule would catch, so that taking any single
rule out turns this file red.
"""

from __future__ import annotations

import time

import pytest

from haso_house.usecases.redaction import MASK, MASKING_RULES, redact_text
from tests.usecases_operator.rig import HEX_TOKEN, JWT, SAFE_URL, SIGNED_PICTURE, TOKENISED_URL

_CAMERA = "rtsp://[redacted]@192.0.2.10:554/stream1"
_MASKED = {
    # Whole URLs: credentials and query.
    "tokenised-url": (f"fetch {TOKENISED_URL} failed", f"fetch {SAFE_URL} failed"),
    "userinfo": ("mqtt://elm:opensesame@broker.example/t", f"mqtt://{MASK}@broker.example/t"),
    "userinfo-with-slash": ("rtsp://admin:open/sesame@192.0.2.10:554/stream1", _CAMERA),
    "userinfo-with-query": ("rtsp://admin:open?sesame@192.0.2.10:554/stream1", _CAMERA),
    "userinfo-with-hash": ("rtsp://admin:open#sesame@192.0.2.10:554/stream1", _CAMERA),
    "fragment": (
        f"see https://elm-cottage.example/local/page#key-{HEX_TOKEN} now",
        f"see https://elm-cottage.example/local/page?{MASK} now",
    ),
    # Relative URLs and bare addresses: the parameter names cannot be listed.
    "relative-url": (
        f"picture at {SIGNED_PICTURE}",
        f"picture at /api/camera_proxy/camera.driveway?{MASK}",
    ),
    "oauth-code": (
        "callback /auth/external/callback?code=abcdef0123456789abcdef&state=xyz done",
        f"callback /auth/external/callback?{MASK} done",
    ),
    "short-key": ("GET /api?key=abcdef123456 failed", f"GET /api?{MASK} failed"),
    "bare-address": (
        "192.0.2.10:8123/api?sig=abc123 refused",
        f"192.0.2.10:8123/api?{MASK} refused",
    ),
    "query-without-a-path": ("retry with page?next=abc123", f"retry with page?{MASK}"),
    # Tokens by their shape.
    "jwt": (f"rejected token {JWT} from the hall", f"rejected token {MASK} from the hall"),
    "long-hex": (f"webhook {HEX_TOKEN} was called", f"webhook {MASK} was called"),
    "hex-without-digits": (f"key hash {'cafe' * 10} stored", f"key hash {MASK} stored"),
    "opaque-path": (
        "cloudhook https://hooks.example/gAAAAABk1aZ9Qx7Lw3vT2yH8nM4pR6sU0bC5dE1fG done",
        f"cloudhook https://hooks.example/{MASK} done",
    ),
    # Headers, and a path that is itself a capability.
    "bearer": ("Authorization: Bearer abcdefgh.ijklmnop", f"Authorization: Bearer {MASK}"),
    "cookie": ("Cookie: session=abc123def456; other=1", f"Cookie: {MASK}"),
    "set-cookie": ("Set-Cookie: sid=abc; Path=/\nnext line", f"Set-Cookie: {MASK}\nnext line"),
    "webhook-path": ("POST /api/webhook/garden-gate-hook 200", f"POST /api/webhook/{MASK} 200"),
    # Values whose name says they are a secret.
    "assignment": ("password: opensesame, user: elm", f"password: {MASK}, user: elm"),
    "json-assignment": ('{"client_secret": "opensesame"}', f'{{"client_secret": "{MASK}"}}'),
    "quoted-with-spaces": ('{"password": "open sesame now"}', f'{{"password": "{MASK}"}}'),
    "single-quoted": ("passphrase = 'open sesame' given", f"passphrase = '{MASK}' given"),
    "quote-never-closed": ('token: "open sesame', f'token: "{MASK}"'),
    "spaced-assignment": (
        "refresh_token = abc api-key:def",
        f"refresh_token = {MASK} api-key:{MASK}",
    ),
    "short-names": (
        "connect failed pwd=opensesame pass=opensesame pin: 1234 psk=abc",
        f"connect failed pwd={MASK} pass={MASK} pin: {MASK} psk={MASK}",
    ),
    "session-and-auth": ("session_id=abc123 auth: xyz", f"session_id={MASK} auth: {MASK}"),
    "webhook-id": ("unregistered webhook_id: garden-gate", f"unregistered webhook_id: {MASK}"),
    "private-key": ("private_key=abc access-key: def", f"private_key={MASK} access-key: {MASK}"),
}


@pytest.mark.parametrize(("text", "expected"), list(_MASKED.values()), ids=list(_MASKED))
def test_token_shaped_content_is_masked(text: str, expected: str) -> None:
    assert redact_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "turned on triggered by automation Morning Lights",
        "Setup of integration homeassistant.components.mqtt is taking over 10 seconds",
        "Error in /config/custom_components/elm_thing/__init__.py line 42",
        "Error in /config/elm.py? maybe",
        "a_very_long_snake_case_name_without_any_digit_in_it stays",
        "light.kitchen_ceiling changed to on at 08:00:03",
        "is the light on/off? yes, what?now, item #3 of issue #42",
        "spin: 3 bypass: on compass: north pinned: true opinion: good",
        "temperature=20.5&humidity=40",
        "the resident elm@elm-cottage.example logged in",
        "",
    ],
)
def test_ordinary_diagnostic_text_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


def test_masking_a_masked_text_again_changes_nothing() -> None:
    for text, _ in _MASKED.values():
        once = redact_text(text)

        assert redact_text(once) == once


def _cost(unit: str, repeats: int) -> float:
    """The quickest of three passes of every rule over `unit` repeated, in seconds."""
    hostile = unit * repeats + " end"
    passes: list[float] = []
    for _ in range(3):
        started = time.perf_counter()
        for pattern, replacement in MASKING_RULES:
            pattern.sub(replacement, hostile)
        passes.append(time.perf_counter() - started)
    return min(passes)


@pytest.mark.parametrize(
    "unit",
    [
        "a-", "a.", "9-", "token-", "aa://", "a://b@", "x://?#", "eyJ-", "eyJ.", "password",
        "/a", "-/", "a?", "?a=", "/?#", "@", "cookie", "cookie:", "/api/webhook/", 'pin:"', "pin ",
    ],
)  # fmt: skip
def test_no_masking_rule_backtracks_its_way_into_quadratic_time(unit: str) -> None:
    short = _cost(unit, 2_000)
    long = _cost(unit, 8_000)

    # Third parties write this text. Four times the text costs a linear rule four times as
    # long, and a rule that backtracks sixteen times as long: the RATIO tells them apart on a
    # slow or a busy machine alike, where a number of seconds would not.
    assert long < 9 * short
