"""Log lines: their shape, their level, and above all what never reaches them."""

from __future__ import annotations

import logging

import pytest

from haso_house.ports.telemetry_events import LOG_EVENTS, LogEvent, LogLevel
from haso_house.telemetry.logging import (
    CONTENT_KEYS,
    MAX_STRING_LENGTH,
    SECRET_KEYS,
    redact,
    redacted,
)
from tests.telemetry.wiring import FORBIDDEN, LONG, Format, configured, json_lines


def test_the_backstop_covers_every_name_the_catalogue_lists() -> None:
    assert set(FORBIDDEN) == SECRET_KEYS | CONTENT_KEYS


@pytest.mark.parametrize("event", list(LogEvent))
def test_an_event_is_written_at_the_level_the_catalogue_fixes(
    event: LogEvent, capsys: pytest.CaptureFixture[str]
) -> None:
    configured().write(event, {})

    (line,) = json_lines(capsys)
    assert line["event"] == event.value
    assert line["level"] == LOG_EVENTS[event].level.value


def test_a_json_line_leads_with_time_level_and_event_and_keeps_none_as_null(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured().write(LogEvent.TOOL_CALL_FINISHED, {"status": "ok", "reason": None})

    (line,) = json_lines(capsys)
    assert list(line)[:3] == ["timestamp", "level", "event"]
    assert str(line["timestamp"]).endswith("Z"), "timestamps are UTC"
    assert line["reason"] is None


def test_the_console_format_is_key_value_text_without_colour_codes_off_a_terminal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured("console").write(LogEvent.CONFIG_LOADED, {"mode": "standalone"})

    captured = capsys.readouterr()
    assert "config.loaded" in captured.err
    assert "mode=standalone" in captured.err
    assert "\x1b[" not in captured.err
    assert captured.out == "", "standard out belongs to the command, not to the log"


def test_lines_below_the_configured_level_are_not_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log = configured(level=LogLevel.WARNING)

    log.write(LogEvent.RESOLVER_RESOLVED, {})
    log.write(LogEvent.SERVER_STARTED, {})
    log.write(LogEvent.HA_LINK_DOWN, {})
    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.error").warning("Invalid HTTP request received.")

    assert [line["event"] for line in json_lines(capsys)] == [
        "ha.link.down",
        "Invalid HTTP request received.",
    ]


@pytest.mark.parametrize("log_format", ["json", "console"])
@pytest.mark.parametrize("event", [LogEvent.SERVER_STOPPING, LogEvent.RESOLVER_RESOLVED])
def test_a_secret_or_spoken_field_never_reaches_the_rendered_line(
    log_format: Format, event: LogEvent, capsys: pytest.CaptureFixture[str]
) -> None:
    configured(log_format).write(event, {**FORBIDDEN, "mode": "standalone"})

    rendered = capsys.readouterr().err
    assert event.value in rendered
    assert "standalone" in rendered, "ordinary fields are untouched"
    for name, value in FORBIDDEN.items():
        assert value not in rendered, name
        assert f'"{name}"' not in rendered
        assert f"{name}=" not in rendered


def test_a_key_is_matched_whatever_its_case_but_never_by_a_part_of_its_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fields = {"Authorization": "Bearer elm-cottage", "TOKEN": "elm", "key_owner": "kitchen-node"}
    configured().write(LogEvent.KEYS_EXPIRING, fields)

    (line,) = json_lines(capsys)
    assert "Authorization" not in line
    assert "TOKEN" not in line
    assert line["key_owner"] == "kitchen-node"


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_a_300_character_string_is_replaced_by_its_length(
    log_format: Format, capsys: pytest.CaptureFixture[str]
) -> None:
    longest_allowed = "y" * MAX_STRING_LENGTH
    configured(log_format).write(
        LogEvent.HA_REQUEST_FAILED, {"error_code": LONG, "rule_id": longest_allowed}
    )

    rendered = capsys.readouterr().err
    assert LONG not in rendered
    assert "<300 characters>" in rendered
    assert longest_allowed in rendered


def test_redaction_reaches_into_lists_and_mappings_and_never_prints_bytes() -> None:
    event: dict[str, object] = {
        "event": "executor.finished",
        "services": ["light.turn_on", LONG],
        "detail": {"token": "elm-cottage", "say": "hello", "note": LONG, "kept": 1},
        "audio": b"\x00" * 640,
        "frame": memoryview(bytearray(320)),
    }

    line = redact(None, "info", event)

    assert line == {
        "event": "executor.finished",
        "services": ["light.turn_on", "<300 characters>"],
        "detail": {"note": "<300 characters>", "kept": 1},
        "audio": "<640 bytes>",
        "frame": "<320 bytes>",
    }


def test_the_same_backstop_serves_values_that_are_not_a_log_line_and_leaves_them_alone() -> None:
    attributes = {**FORBIDDEN, "status": "ok", "error_code": LONG}

    kept = redacted(attributes)

    assert kept == {"status": "ok", "error_code": "<300 characters>"}
    assert attributes["error_code"] == LONG, "the caller's mapping is not changed"
    assert set(FORBIDDEN) <= set(attributes)


def test_with_log_content_on_spoken_text_survives_on_debug_lines_only_and_secrets_never(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log = configured(log_content=True)

    log.write(LogEvent.RESOLVER_RESOLVED, dict(FORBIDDEN))
    log.write(LogEvent.SERVER_STOPPING, dict(FORBIDDEN))

    debug, info = json_lines(capsys)
    assert debug["level"] == "debug"
    assert {name: debug[name] for name in CONTENT_KEYS} == {
        name: FORBIDDEN[name] for name in CONTENT_KEYS
    }
    assert not SECRET_KEYS & set(debug)
    assert info["level"] == "info"
    assert not (SECRET_KEYS | CONTENT_KEYS) & set(info)


def test_with_log_content_on_a_long_transcript_is_still_only_a_length(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured(log_content=True).write(LogEvent.RESOLVER_RESOLVED, {"transcript": LONG})

    (line,) = json_lines(capsys)
    assert line["transcript"] == "<300 characters>"
