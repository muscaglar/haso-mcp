"""Records from libraries, and the process-wide side of `configure_logging`."""

from __future__ import annotations

import io
import json
import logging
import sys
from collections.abc import Iterator

import pytest

from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.telemetry.logging import ROOT_HANDLER_NAME, configure_logging
from tests.telemetry.wiring import FORBIDDEN, LONG, Format, configured, json_lines

CREDENTIAL = "elm-cottage-ha-credential"


@pytest.fixture
def printed_by_an_earlier_handler() -> Iterator[io.StringIO]:
    """What a handler prints that was on the root logger BEFORE logging was configured.

    It stands for the one the MCP SDK's `basicConfig` installs when a server object is built
    first: plain text, the record's message, the full traceback.
    """
    printed = io.StringIO()
    earlier = logging.StreamHandler(printed)
    root = logging.getLogger()
    root.addHandler(earlier)
    yield printed
    root.removeHandler(earlier)


@pytest.fixture
def chatty_library() -> Iterator[logging.Logger]:
    """A library logger with a level of its own, as the HTTP server gives each of its loggers."""
    library = logging.getLogger("somelib.transport")
    library.setLevel(logging.DEBUG)
    yield library
    library.setLevel(logging.NOTSET)


def test_lines_follow_standard_error_when_it_is_replaced_after_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = configured()
    replaced = io.StringIO()
    monkeypatch.setattr(sys, "stderr", replaced)

    log.write(LogEvent.SERVER_STOPPING, {})
    logging.getLogger("uvicorn.error").warning("Shutting down")

    events = [json.loads(line)["event"] for line in replaced.getvalue().splitlines()]
    assert events == ["server.stopping", "Shutting down"]


def test_a_record_from_a_library_passes_the_same_redaction(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()

    logging.getLogger("mcp.server").info("request body: %s", LONG)
    logging.getLogger("uvicorn.error").info("Application startup complete.")

    body, startup = json_lines(capsys)
    assert body["event"] == f"<{len('request body: ') + 300} characters>"
    assert body["logger"] == "mcp.server"
    assert startup["event"] == "Application startup complete."
    assert startup["level"] == "info"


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
        native = configure_logging(log_format="json", level=LogLevel.DEBUG, log_content=False)
        native.error("tool.call.crashed", exc_info=error)

    rendered = capsys.readouterr().err
    library, ours = (json.loads(line) for line in rendered.splitlines())
    assert library["error_type"] == "LookupError"
    assert ours["error_type"] == "LookupError"
    assert "lock.front_door" not in rendered
    assert "Traceback" not in rendered


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_a_traceback_is_kept_on_a_debug_line_only(
    log_format: Format, capsys: pytest.CaptureFixture[str]
) -> None:
    configured(log_format)

    try:
        raise LookupError("no such entity")
    except LookupError:
        logging.getLogger("websockets").debug("connection closed", exc_info=True)

    rendered = capsys.readouterr().err
    assert "Traceback" in rendered
    assert "LookupError" in rendered


def test_exc_info_without_an_exception_is_dropped_quietly(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger = configure_logging(log_format="json", level=LogLevel.DEBUG, log_content=False)

    logger.debug("resolver.resolved", exc_info=True)
    logger.debug("resolver.resolved", exc_info=(None, None, None))

    for line in json_lines(capsys):
        assert set(line) == {"timestamp", "level", "event"}


def test_configuring_first_makes_a_later_basic_config_a_no_op(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()

    configured()
    (installed,) = root.handlers
    logging.basicConfig(level=logging.DEBUG, handlers=[logging.NullHandler()])

    assert root.handlers == [installed], "the SDK's basicConfig must not add its own handler"


def test_configuring_again_replaces_the_root_handler_instead_of_doubling_the_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configured()
    configured("console")
    configured()
    logging.getLogger("uvicorn.error").warning("once")

    assert [known.get_name() for known in logging.getLogger().handlers] == [ROOT_HANDLER_NAME]
    assert [line["event"] for line in json_lines(capsys)] == ["once"]


def test_a_handler_installed_before_configuration_can_no_longer_print_an_unredacted_record(
    printed_by_an_earlier_handler: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    configured()

    try:
        raise LookupError(f"no such entity: lock.front_door token={CREDENTIAL}")
    except LookupError:
        logging.getLogger("mcp.server").exception("Tool crashed")

    assert printed_by_an_earlier_handler.getvalue() == "", "the record went out a second time"
    (line,) = json_lines(capsys)
    assert (line["event"], line["error_type"]) == ("Tool crashed", "LookupError")
    assert CREDENTIAL not in json.dumps(line)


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
