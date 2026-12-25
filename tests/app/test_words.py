"""`audit_text_days`: the server takes old words out of its trail at the start and once a day."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

from haso_house.audit import AUDIT_FILE
from haso_house.ports import LogEvent, TelemetryValue
from haso_house.testing import RecordingTelemetry
from haso_mcp.app.words import OldWords
from tests.app.harness import WAIT_S, Elm, Running
from tests.audit_log import disk
from tests.audit_log.disk import as_line
from tests.audit_log.test_forget_words import said

DAY_S = 86_400


class Heard(RecordingTelemetry):
    """Lets a test wait, in real time, for what a pass says when it is done: it runs in a thread."""

    def __init__(self) -> None:
        super().__init__()
        self._something = asyncio.Event()

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        super().event(event, **fields)
        self._something.set()

    async def until(self, event: LogEvent, times: int) -> None:
        async with asyncio.timeout(WAIT_S):
            while len(self.events_named(event)) < times:
                self._something.clear()
                await self._something.wait()


async def test_words_go_once_they_are_as_old_as_the_setting_says(tmp_path: Path) -> None:
    telemetry = Heard()
    clock = Elm(telemetry=telemetry).clock
    trail = tmp_path / AUDIT_FILE
    disk.write(trail, *(as_line(said(second)) for second in (-3 * DAY_S, -DAY_S - 1)))

    running = asyncio.create_task(OldWords(trail, 2, clock, telemetry).run())
    await telemetry.until(LogEvent.AUDIT_WORDS_FORGOTTEN, 1)
    assert ["text" in line for line in disk.lines_of(trail)] == [False, True]

    await clock.advance(DAY_S)
    await telemetry.until(LogEvent.AUDIT_WORDS_FORGOTTEN, 2)
    assert ["text" in line for line in disk.lines_of(trail)] == [False, False]

    await clock.advance(DAY_S)  # a day with nothing to take out is not worth a line in the log
    async with asyncio.timeout(WAIT_S):
        while not clock.sleepers:
            await clock.settle()
    told = telemetry.events_named(LogEvent.AUDIT_WORDS_FORGOTTEN)
    assert [each.fields for each in told] == [{"lines": 1}, {"lines": 1}]

    trail.unlink()
    disk.make_directory(trail)  # a disk that gives errors ends no service: it tries again
    await clock.advance(DAY_S)
    await telemetry.until(LogEvent.AUDIT_WORDS_FAILED, 1)
    assert not running.done()
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


async def test_the_server_keeps_words_for_ever_unless_it_is_told_a_number_of_days(
    tmp_path: Path,
) -> None:
    trail = tmp_path / AUDIT_FILE
    kept: list[bool] = []
    for days in (None, 30):
        disk.write(trail, as_line(said(-31 * DAY_S)))
        telemetry = Heard()
        elm = Elm(telemetry=telemetry)
        real_trail = dataclasses.replace(elm.overrides(), audit=None)
        server = elm.container(tmp_path, real_trail, audit_text_days=days)
        running = await Running.start(elm, server)
        if days is not None:
            await telemetry.until(LogEvent.AUDIT_WORDS_FORGOTTEN, 1)
        await running.stop()
        kept.append("text" in disk.lines_of(trail)[0])

    assert kept == [True, False]
