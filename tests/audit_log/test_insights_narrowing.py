"""What `insights` says of a client's own `confirm` and `routines`, and that it says nothing else.

docs/CONTRACTS.md section 7. An owner who narrows one client reads here, a week later, whether its
question is mostly answered yes, and which routine it keeps asking for that its list leaves out.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TypedDict

from haso_house.audit import AUDIT_FILE, JsonlAuditLog
from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    ClientConfirm,
    ClientId,
    ClientLimits,
    DecisionOutcome,
    EntryPoint,
    EnvelopeStatus,
    ReasonCode,
    RequestId,
    RoutineId,
    Tier,
)
from haso_house.insights import Narrowing, render_json, render_text, summarise
from haso_house.testing import (
    ELM_EPOCH,
    LOUNGE_NODE_KEY,
    Elm,
    RecordingTelemetry,
    client_entry,
    lounge_node,
)
from tests.cli.conftest import CommandLine
from tests.e2e.harness import act, edited_clients, open_cottage


class _Stretch(TypedDict):
    since: datetime
    until: datetime


WEEK: _Stretch = {"since": ELM_EPOCH, "until": ELM_EPOCH + timedelta(days=7)}
GOODNIGHT, WELCOME = RoutineId("goodnight"), RoutineId("welcome_home")
TITLE = "Clients asked first (`confirm`), or with a list of `routines` (clients.yaml)"
ASKED, LET_RUN = DecisionOutcome.NEEDS_CONFIRMATION, DecisionOutcome.APPROVED
MINTED, CONSUMED = AuditEvent.MINTED, AuditEvent.CONSUMED


def decision(outcome: DecisionOutcome, client: str = "lounge-node", **more: object) -> AuditRecord:
    base = AuditRecord(at=ELM_EPOCH, kind=AuditKind.DECISION, client_id=ClientId(client))
    return replace(base, tool=EntryPoint.RUN_ROUTINE, outcome=outcome, **more)


def challenge(event: AuditEvent, client: str = "lounge-node", **more: object) -> AuditRecord:
    base = AuditRecord(at=ELM_EPOCH, kind=AuditKind.CHALLENGE, client_id=ClientId(client))
    return replace(base, event=event, **more)


def left_out(routine: RoutineId, client: str = "lounge-node", **more: object) -> AuditRecord:
    refused, reason = DecisionOutcome.REFUSED, ReasonCode.OUT_OF_SCOPE
    return decision(refused, client, reason=reason, routine=routine, **more)


def test_each_narrowed_client_has_one_row_of_questions_answers_and_routines_left_out() -> None:
    own = {"confirm": ClientConfirm.ALWAYS}
    report = summarise(
        [
            *[challenge(MINTED, **own) for _ in range(3)],
            challenge(CONSUMED, **own),
            # A fourth that could not be asked: too many questions stood open already.
            *[decision(ASKED, tier=Tier.KEY_ALONE, **own) for _ in range(4)],
            decision(LET_RUN, tier=Tier.KEY_ALONE, **own),
            left_out(WELCOME),
            *[left_out(GOODNIGHT) for _ in range(2)],
            left_out(GOODNIGHT, "hall-phone"),
            # What another rule asked about, and what nobody was asked about, are not in it.
            decision(ASKED, "kitchen-node", tier=Tier.WITNESS),
            challenge(MINTED, "kitchen-node"),
            challenge(CONSUMED, "kitchen-node"),
            decision(LET_RUN, "kitchen-node", tier=Tier.KEY_ALONE),
            # Nor is what only a rehearsal would have asked, or left out.
            decision(ASKED, "study-node", dry_run=True, tier=Tier.KEY_ALONE, **own),
            left_out(GOODNIGHT, dry_run=True),
        ],
        **WEEK,
    )

    assert report.narrowing == (
        Narrowing("hall-phone", confirm_asked=0, confirm_yes=0, routines_left_out={"goodnight": 1}),
        Narrowing(
            "lounge-node",
            confirm_asked=3,
            confirm_yes=1,
            routines_left_out={"goodnight": 2, "welcome_home": 1},
        ),
    )
    paragraph = next(p for p in render_text(report).split("\n\n") if p.startswith(TITLE))
    assert [row.split() for row in paragraph.splitlines()[2:]] == [
        ["hall-phone", "0", "0", "goodnight", "1x"],
        ["lounge-node", "3", "1", "goodnight", "2x,", "welcome_home", "1x"],
    ]
    assert json.loads(render_json(report))["narrowing"][0] == {
        "client": "hall-phone",
        "confirm_asked": 0,
        "confirm_yes": 0,
        "routines_left_out": {"goodnight": 1},
    }


def test_a_week_with_no_narrowed_client_reads_as_it_did_before_the_two_keys() -> None:
    report = summarise([decision(ASKED, tier=Tier.WITNESS), decision(LET_RUN)], **WEEK)

    assert report.narrowing == ()
    assert TITLE not in render_text(report)


def test_a_routine_left_out_is_counted_under_its_true_reason() -> None:
    """The client was answered `unknown_routine`; the owner reads `out_of_scope`, as for a light."""

    def answered(request: str) -> AuditRecord:
        base = AuditRecord(at=ELM_EPOCH, kind=AuditKind.TOOL_CALL, request_id=RequestId(request))
        base = replace(base, tool=EntryPoint.RUN_ROUTINE, status=EnvelopeStatus.REFUSED)
        return replace(base, reason=ReasonCode.UNKNOWN_ROUTINE)

    unknown = decision(
        DecisionOutcome.REFUSED, reason=ReasonCode.UNKNOWN_ROUTINE, request_id=RequestId("r-2")
    )
    withheld = left_out(GOODNIGHT, request_id=RequestId("r-1"))
    report = summarise([withheld, answered("r-1"), unknown, answered("r-2")], **WEEK)

    assert report.refusals == {"out_of_scope": 1, "unknown_routine": 1}


async def test_only_a_question_that_was_asked_is_counted_as_one() -> None:
    """Two may stand unanswered in ten minutes: the third and the fourth lamp ask nobody."""
    limits = ClientLimits(challenge_mints_per_10_min=2)
    narrowed = replace(lounge_node(), confirm=ClientConfirm.ALWAYS, limits=limits)
    clients = edited_clients("lounge-node", client_entry(narrowed, LOUNGE_NODE_KEY))
    async with open_cottage(clients=clients) as cottage:
        for key in ("a", "b", "c", "d"):
            lamp = act("turn_on", key, ids=[Elm.lounge_lamp])
            await cottage.call(LOUNGE_NODE_KEY, "act", lamp)
        report = summarise(cottage.audit.records, **WEEK)

    assert report.narrowing == (Narrowing("lounge-node", 2, 0, {}),)
    assert report.refusals == {"challenge_mint_limited": 2}


async def test_what_a_client_with_no_routine_called_for_is_in_the_report() -> None:
    narrowed = replace(lounge_node(), routines=frozenset[RoutineId]())
    clients = edited_clients("lounge-node", client_entry(narrowed, LOUNGE_NODE_KEY))
    async with open_cottage(clients=clients) as cottage:
        run = {"routine": GOODNIGHT, "idempotency_key": "a"}
        await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)
        report = summarise(cottage.audit.records, **WEEK)

    assert report.narrowing == (Narrowing("lounge-node", 0, 0, {"goodnight": 1}),)
    assert report.refusals == {"out_of_scope": 1}


async def test_the_trail_the_server_writes_reads_back_from_the_disk_as_that_row(
    tmp_path: Path,
) -> None:
    narrowed = replace(lounge_node(), confirm=ClientConfirm.ALWAYS, routines=frozenset({GOODNIGHT}))
    clients = edited_clients("lounge-node", client_entry(narrowed, LOUNGE_NODE_KEY))
    lamp = act("turn_on", "a", ids=[Elm.lounge_lamp])
    async with open_cottage(clients=clients) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, "act", lamp)
        await cottage.call(LOUNGE_NODE_KEY, "act", lamp, state=asked.state, confirm=True)
        for routine in (GOODNIGHT, WELCOME, "nobodys"):
            run = {"routine": routine, "idempotency_key": routine}
            await cottage.call(LOUNGE_NODE_KEY, "run_routine", run)
        log = JsonlAuditLog(tmp_path / AUDIT_FILE, RecordingTelemetry(), clock=cottage.clock)
        for record in cottage.audit.records:
            await log.record(record)

    report = await CommandLine(tmp_path, clock=cottage.clock)("insights")

    assert (report.code, report.err) == (0, "")
    paragraph = next(p for p in report.out.split("\n\n") if p.startswith(TITLE))
    assert paragraph.splitlines()[-1].split() == ["lounge-node", "2", "1", "welcome_home", "1x"]
    assert "nobodys" not in report.out, "a name nobody declared is never recorded"
