"""A long reply is shaped a batch at a time, because the event loop belongs to every client.

Masking two thousand logbook lines is work for the processor that no time limit can interrupt.
The voice mount, the link to Home Assistant and every five-second service call share the loop,
so the shaping gives way between batches, and that is also where it can be stopped.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from haso_house.domain.diagnostics import HistoryRequest
from haso_house.domain.entry_points import EntryPoint
from haso_house.testing.builders import make_state
from haso_house.testing.fake_clock import ELM_EPOCH
from haso_house.usecases.operator import SHAPING_BATCH
from tests.usecases_operator.rig import PORCH, Bench, bench, rows_of

ROWS = 2000


def _with_a_long_past() -> Bench:
    rig = bench()
    for second in range(ROWS):
        at = ELM_EPOCH - timedelta(seconds=second + 1)
        rig.house.recorder.remember(make_state(PORCH, "on" if second % 2 else "off", at))
    return rig


class OtherWork:
    """Stands for everything else the server does: it counts the turns the event loop gives it."""

    def __init__(self, rig: Bench) -> None:
        self._clock = rig.clock
        self.turns = 0

    async def run(self, turns: int | None = None) -> None:
        """Take `turns` turns of the event loop, or go on until cancelled."""
        while turns is None or self.turns < turns:
            self.turns += 1
            await self._clock.sleep(0)


@pytest.mark.parametrize("tool", ["history", "logbook"])
async def test_other_work_gets_a_turn_after_every_batch_of_a_long_reply(tool: str) -> None:
    rig = _with_a_long_past()
    others = OtherWork(rig)
    working = asyncio.ensure_future(others.run())

    answer = await getattr(rig.operator, tool)(rig.ctx(EntryPoint(tool)), HistoryRequest((PORCH,)))
    working.cancel()
    await asyncio.gather(working, return_exceptions=True)

    assert len(rows_of(answer)) == ROWS
    assert others.turns >= ROWS // SHAPING_BATCH - 1


async def test_a_caller_that_hangs_up_stops_a_long_reply_halfway() -> None:
    rig = _with_a_long_past()
    call = asyncio.ensure_future(
        rig.operator.logbook(rig.ctx(EntryPoint.LOGBOOK), HistoryRequest((PORCH,)))
    )

    await OtherWork(rig).run(turns=10)
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert rig.guard.concluded == []
    assert rig.telemetry.events == []
    assert rig.clock.sleepers == 0
