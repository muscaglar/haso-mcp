"""`haso-mcp-demo`: the tour shows each rule doing what it says, and `serve` serves the cottage."""

from __future__ import annotations

import pytest
from starlette.types import ASGIApp

from haso_demo import main
from haso_demo.client import running
from haso_demo.cottage import DEMO_KEYS


def test_the_tour_shows_every_rule_doing_what_it_says(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tour"]) == 0

    told = capsys.readouterr().out
    answers = [line.strip() for line in told.splitlines() if line.strip().startswith("->")]
    assert answers == [
        "-> ok",  # a key alone, in its own room
        "-> needs_confirmation / witness_required",
        "-> ok",  # once the button was pressed
        "-> refused / never_tier",
        "-> refused / tainted_session",
        "-> miss / no_match",  # out of reach
        "-> miss / no_match",  # absent
    ]
    assert "The blind is now open." in told
    assert "The two answers are identical." in told
    assert "Any tool that changes the house among them: False." in told
    assert "2 execution records" in told  # the lights, and the blind once pressed for


def test_serve_prints_how_to_connect_and_serves_until_the_server_stops(
    capsys: pytest.CaptureFixture[str],
) -> None:
    served: list[ASGIApp] = []

    async def one_start_and_stop(app: ASGIApp) -> None:
        async with running(app):  # start-up must succeed: clients, house and watchers
            served.append(app)

    assert main(["serve", "--port", "9123"], serve=one_start_and_stop) == 0

    told = capsys.readouterr().out
    assert len(served) == 1
    assert "http://127.0.0.1:9123" in told
    assert all(demo.key in told and demo.client in told for demo in DEMO_KEYS)
