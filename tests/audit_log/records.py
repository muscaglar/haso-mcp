"""Audit records from the fictional Elm Cottage that a test can tell apart."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta

from haso_house.domain.audit import AuditKind, AuditRecord
from haso_house.domain.ids import ClientId, RequestId
from haso_house.testing.fake_clock import ELM_EPOCH


def numbered(number: int, kind: AuditKind = AuditKind.DECISION) -> AuditRecord:
    """A record known by its number. Every number below 10000 takes the same room in a file."""
    return AuditRecord(
        at=ELM_EPOCH + timedelta(seconds=number),
        kind=kind,
        request_id=RequestId(f"request-{number:04d}"),
        client_id=ClientId("kitchen-node"),
    )


def numbers(records: Iterable[AuditRecord]) -> list[int]:
    """The numbers of records made by `numbered`, in the order given."""
    return [int(str(record.request_id).removeprefix("request-")) for record in records]


def as_line(record: AuditRecord) -> bytes:
    """A record the way any JSON-lines writer would put it in a file."""
    return json.dumps(record.to_wire()).encode() + b"\n"


def filling(number: int, line_bytes: int) -> AuditRecord:
    """A `numbered` record whose `as_line` takes exactly `line_bytes`, made up with things said."""
    empty = replace(numbered(number), text="")
    return replace(empty, text="a" * (line_bytes - len(as_line(empty))))
