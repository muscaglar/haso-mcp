"""Log lines: their shape and level, what never reaches them, and the records of libraries."""

from __future__ import annotations

import io
import json
import logging
import sys
from collections.abc import Iterator

import pytest

from haso_house.ports import LogEvent, LogLevel
from haso_house.telemetry import configure_logging
from haso_house.telemetry.logging import (
    CONTENT_KEYS,
    ROOT_HANDLER_NAME,
    SECRET_KEYS,
    redact,
    write_event,
)
from tests.telemetry.wiring import FORBIDDEN, LONG, Format, configured, json_lines

CREDENTIAL = "elm-cottage-ha-credential"


def test_the_backstop_covers_every_name_the_catalogue_lists() -> None:
    assert set(FORBIDDEN) == SECRET_KEYS | CONTENT_KEYS


def test_a_json_line_leads_with_time_level_and_event_and_keeps_none_as_null(
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_event(configured(), LogEvent.TOOL_CALL_FINISHED, {"status": "ok", "reason": None})

    (line,) = json_lines(capsys)
    assert list(line)[:3] == ["timestamp", "level", "event"]
    assert str(line["timestamp"]).endswith("Z"), "timestamps are UTC"
    assert line["reason"] is None


def test_lines_below_the_configured_level_are_not_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger = configured(level=LogLevel.WARNING)

    write_event(logger, LogEvent.RESOLVER_RESOLVED, {})
    write_event(logger, LogEvent.SERVER_STARTED, {})
    write_event(logger, LogEvent.HA_LINK_DOWN, {})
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
    write_event(configured(log_format), event, {**FORBIDDEN, "mode": "standalone"})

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
    write_event(configured(), LogEvent.KEYS_EXPIRING, fields)

    (line,) = json_lines(capsys)
    assert "Authorization" not in line
    assert "TOKEN" not in line
    assert line["key_owner"] == "kitchen-node"


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_a_300_character_string_is_replaced_by_its_length(
    log_format: Format, capsys: pytest.CaptureFixture[str]
) -> None:
    longest_allowed, one_too_many = "y" * 256, "z" * 257  # docs/TELEMETRY.md section 6 rule 4
    fields = {"error_code": LONG, "rule_id": longest_allowed, "clamp_id": one_too_many}
    write_event(configured(log_format), LogEvent.HA_REQUEST_FAILED, fields)

    rendered = capsys.readouterr().err
    assert LONG not in rendered
    assert "<300 characters>" in rendered
    assert longest_allowed in rendered
    assert one_too_many not in rendered
    assert "<257 characters>" in rendered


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


@pytest.fixture
def chatty_library() -> Iterator[logging.Logger]:
    """A library logger with a level of its own, as the HTTP server gives each of its loggers."""
    library = logging.getLogger("somelib.transport")
    library.setLevel(logging.DEBUG)
    yield library
    library.setLevel(logging.NOTSET)


def test_what_a_library_attaches_to_a_record_as_extra_is_never_rendered(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()

    logging.getLogger("mcp.server").info("Processing request", extra={**FORBIDDEN, "harmless": 1})

    (line,) = json_lines(capsys)
    assert set(line) == {"timestamp", "level", "event", "logger"}, "no extra is copied, good or bad"


def test_a_record_that_cannot_be_formatted_never_prints_its_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()

    logging.getLogger("somelib").info("token is %d", CREDENTIAL)

    rendered = capsys.readouterr().err
    assert CREDENTIAL not in rendered
    assert "Logging error" not in rendered, "the stock handler's dump of message and arguments"
    (line,) = (json.loads(text) for text in rendered.splitlines())
    assert (line["event"], line["level"]) == ("telemetry.export.failed", "warning")
    assert (line["exporter"], line["error_type"]) == ("logs", "TypeError")


def test_a_lost_record_is_lost_quietly_when_the_stream_itself_is_what_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured()
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)

    logging.getLogger("uvicorn.error").warning("Shutting down")


def test_an_exception_is_logged_as_its_class_name_without_message_or_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()

    try:
        raise LookupError("no such entity: lock.front_door")
    except LookupError as error:
        logging.getLogger("mcp.server").exception("Tool crashed")
        native = configure_logging(log_format="json", level=LogLevel.DEBUG)
        native.error("tool.call.crashed", exc_info=error)

    rendered = capsys.readouterr().err
    library, ours = (json.loads(line) for line in rendered.splitlines())
    assert library["error_type"] == "LookupError"
    assert ours["error_type"] == "LookupError"
    assert "lock.front_door" not in rendered
    assert "Traceback" not in rendered


def _fail_while_holding_the_credential() -> None:
    token = CREDENTIAL
    raise LookupError(f"no such entity (holding {len(token)} characters)")


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_a_debug_line_keeps_the_traceback_but_never_the_local_variables_of_a_frame(
    log_format: Format, capsys: pytest.CaptureFixture[str]
) -> None:
    configured(log_format)

    try:
        _fail_while_holding_the_credential()
    except LookupError:
        logging.getLogger("websockets").debug("connection closed", exc_info=True)

    rendered = capsys.readouterr().err
    assert "Traceback" in rendered
    assert "LookupError" in rendered
    assert CREDENTIAL not in rendered, "the console's default traceback (`rich`) prints locals"


def test_configuring_again_replaces_the_root_handler_instead_of_doubling_the_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()
    configured("console")
    configured()
    logging.getLogger("uvicorn.error").warning("once")

    assert [known.get_name() for known in logging.getLogger().handlers] == [ROOT_HANDLER_NAME]
    assert [line["event"] for line in json_lines(capsys)] == ["once"]


def test_a_library_logger_with_a_level_of_its_own_cannot_write_below_the_configured_level(
    chatty_library: logging.Logger, capsys: pytest.CaptureFixture[str]
) -> None:
    configured(level=LogLevel.WARNING)

    try:
        raise LookupError(f"no such entity: lock.front_door token={CREDENTIAL}")
    except LookupError:
        chatty_library.debug("connection closed", exc_info=True)
    chatty_library.warning("reconnecting")

    rendered = capsys.readouterr().err
    assert [json.loads(line)["event"] for line in rendered.splitlines()] == ["reconnecting"]
    assert CREDENTIAL not in rendered, "a debug traceback quotes the exception's message"
