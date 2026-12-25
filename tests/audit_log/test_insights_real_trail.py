"""Insights over the trail the REAL server writes: Elm Cottage behind the app, then the report.

Hand-made records say what somebody believed the server writes. These scenarios call the server
as a node does and hand `summarise` the records it really left; the last one also takes them
through the real log file and the `haso-mcp insights` command, as the owner gets them.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from haso_house.audit import AUDIT_FILE, JsonlAuditLog
from haso_house.domain import EntityId, Recognition, RecognitionSource
from haso_house.insights import Insights, render_text, summarise
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse, RecordingTelemetry
from tests.cli.conftest import CommandLine
from tests.e2e.harness import Cottage, act, open_cottage

BEDROOM_LIGHT = "turn on the bedroom light"
"""Understood by the house, and outside the kitchen node's reach."""
BEDROOM_CEILING = EntityId("light.bedroom_ceiling")


def _teach_the_bedroom_light(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(BEDROOM_CEILING,))
    house.script_sentence(BEDROOM_LIGHT, heard)


def _report(cottage: Cottage) -> Insights:
    until = cottage.clock.now()
    return summarise(cottage.audit.records, since=until - timedelta(days=7), until=until)


async def _say(cottage: Cottage, text: str, key: str) -> tuple[str | None, str | None]:
    sentence = {"text": text, "idempotency_key": key}
    return (await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", sentence)).outcome


async def test_a_sentence_understood_and_out_of_reach_is_a_refusal_not_one_to_teach() -> None:
    async with open_cottage(_teach_the_bedroom_light) as cottage:
        answers = [await _say(cottage, BEDROOM_LIGHT, f"turn-{n}") for n in range(3)]
        out_of_reach_only = _report(cottage)
        answers.append(await _say(cottage, "open sesame", "turn-3"))
        with_a_true_miss = _report(cottage)

    assert {status for status, _ in answers} == {"miss"}, "no oracle: the node hears a plain miss"
    assert out_of_reach_only.refusals == {"out_of_scope": 3}
    assert out_of_reach_only.missed == ()
    assert "add an alias" not in render_text(out_of_reach_only), "an alias cannot widen a scope"
    assert with_a_true_miss.refusals == {"out_of_scope": 3}
    assert [missed.times for missed in with_a_true_miss.missed] == [1]
    assert "add an alias" in render_text(with_a_true_miss)


async def test_a_thing_the_house_does_not_have_was_refused_to_nobody() -> None:
    async with open_cottage() as cottage:
        answer = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", "turn-1", ids=["light.no"])
        )
        report = _report(cottage)

    assert answer.outcome == ("miss", "no_match")
    assert report.refusals == {}, "no scope to widen, and nothing policy.yaml said no to"


async def test_every_call_of_the_table_is_in_one_of_its_columns() -> None:
    async with open_cottage() as cottage:
        kitchen = act("turn_on", ids=[Elm.kitchen_ceiling])
        ended = [
            await cottage.call(KITCHEN_NODE_KEY, "act", kitchen),
            await cottage.call(
                KITCHEN_NODE_KEY, "act", act("turn_on", "turn-2", area="hallway", domain="light")
            ),
            await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "turn-3", ids=["light.no"])),
            await cottage.call(
                KITCHEN_NODE_KEY, "act", act("open", "turn-4", ids=[Elm.lounge_blind])
            ),
        ]
        cottage.link.disconnect()
        await cottage.clock.settle()
        ended.append(
            await cottage.call(
                KITCHEN_NODE_KEY, "act", act("turn_off", "turn-5", ids=[Elm.kitchen_ceiling])
            )
        )
        report = _report(cottage)

    assert [answer.outcome[0] for answer in ended] == [
        "ok",
        "refused",
        "miss",
        "needs_confirmation",
        "unavailable",
    ]
    (row,) = report.calls
    assert (row.calls, row.ok, row.refused, row.miss) == (5, 1, 1, 1)
    assert (row.partial, row.needs_confirmation, row.unavailable) == (0, 1, 1)
    heading, shown = render_text(report).split("\n\n")[1].splitlines()[1:]
    assert heading.split("  ")[-6:] == [
        "ok",
        "partial",
        "refused",
        "asked to confirm",
        "unavailable",
        "miss",
    ]
    assert shown.split() == ["kitchen-node", "act", "5", "1", "0", "1", "1", "1", "1"]


async def test_an_evening_as_the_server_wrote_it_reads_back_from_the_disk_as_the_owners_report(
    tmp_path: Path,
) -> None:
    open_blind = act("open", "turn-2", ids=[Elm.lounge_blind])
    light_on = act("turn_on", "turn-3", ids=[Elm.kitchen_ceiling])
    rehearsal = act("turn_off", "turn-5", ids=[Elm.kitchen_ceiling]) | {"dry_run": True}
    async with open_cottage() as cottage:
        missed = await _say(cottage, "open sesame", "turn-1")
        asked = await cottage.call(KITCHEN_NODE_KEY, "act", open_blind)
        opened = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, open_blind, asked.state, Elm.kitchen_button
        )
        lit = await cottage.call(KITCHEN_NODE_KEY, "act", light_on)
        undone = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "turn-4"})
        rehearsed = await cottage.call(KITCHEN_NODE_KEY, "act", rehearsal)
        # The cottage keeps its trail in memory. `serve` hands each of these records to the
        # real log, which has an allow-list of its own, and `insights` reads that file.
        log = JsonlAuditLog(tmp_path / AUDIT_FILE, RecordingTelemetry(), clock=cottage.clock)
        for record in cottage.audit.records:
            await log.record(record)

    report = await CommandLine(tmp_path, clock=cottage.clock)("insights")

    ended = [missed[0], *(answer.outcome[0] for answer in (asked, opened, lit, undone, rehearsed))]
    assert ended == ["miss", "needs_confirmation", "ok", "ok", "ok", "ok"]
    assert (report.code, report.err) == (0, "")
    witness = _paragraph(report.out, "Witness")
    assert witness[0].startswith("Witness: 1 asked for, 1 given; from the prompt to the press p50 ")
    assert witness[1:] == ["  act cover  1"]
    assert _paragraph(report.out, "Actions") == [
        "Actions: 3 carried out (1 an undo); failed: 0; dry runs: 1"
    ]
    misses = _paragraph(report.out, "Fast-path misses")
    assert misses[0].startswith("Fast-path misses: 1; different sentences: 1,")
    assert misses[1].startswith("  1x  (words not kept; sha256 "), "a miss leaves its digest only"
    assert "sesame" not in report.out
    timed = [row.split()[0] for row in _paragraph(report.out, "Request duration per tool")[1:]]
    assert timed == ["act", "handle_utterance", "undo"], "every call was timed, and the time kept"


def _paragraph(report: str, begins: str) -> list[str]:
    """The lines of the ONE paragraph of the text report that begins with `begins`."""
    (found,) = [text for text in report.strip().split("\n\n") if text.startswith(begins)]
    return found.splitlines()
