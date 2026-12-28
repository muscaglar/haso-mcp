"""One line of the audit trail without what a person said in it: the pure half of `forget_words`."""

from __future__ import annotations

import json
from collections.abc import Container, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import cast

UTTERANCE_FIELDS = frozenset({"text", "text_digest"})
_WORDS = b'"text'
"""What a line that holds either of them holds: the digest's name begins like the text's."""


@dataclass(frozen=True, slots=True)
class SaidBy:
    """Whose words leave the trail: those of `clients`, and everything said before `before`."""

    clients: Container[str]
    before: datetime | None = None

    def taken_out_of(self, line: bytes) -> bytes:
        """The line without its words when they are to go, else the very same object.

        A line that is no record and holds words (it was torn) loses what follows them: nobody can
        say whose they were or when, and no reader can use the line.
        """
        if _WORDS not in line:
            return line
        wire: object = None
        with suppress(ValueError, RecursionError):
            wire = json.loads(line)
        if not isinstance(wire, dict):
            return line[: line.index(_WORDS)] + b"\n"
        record = cast("dict[str, object]", wire)
        if not (UTTERANCE_FIELDS & record.keys() and self._names(record)):
            return line
        return as_line(
            {name: kept for name, kept in record.items() if name not in UTTERANCE_FIELDS}
        )

    def _names(self, record: Mapping[str, object]) -> bool:
        whose = record.get("client_id")
        if isinstance(whose, str) and whose in self.clients:
            return True
        try:
            at = datetime.fromisoformat(str(record.get("at")))
            return self.before is not None and at < self.before
        except (ValueError, TypeError):
            return True  # a date nobody can compare: its words would stay for ever


def as_line(wire: Mapping[str, object]) -> bytes:
    """One record's wire form as one line of the log."""
    return json.dumps(wire, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
