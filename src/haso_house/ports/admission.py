"""The call guard port: the one place where a call is admitted and where it is accounted for.

Every use case begins with `admit` and ends with `conclude`, on EVERY path: a refusal from
`admit` is concluded too, and then nothing else happens. Keeping both behind one port means the
kind, scope and suspension checks, the rate limit, the call's audit record and its metrics exist
exactly once (`haso_house.usecases.admission`), instead of once per use case.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.context import CallContext
from haso_house.domain.envelope import ToolEnvelope


class CallGuard(Protocol):
    """Admission before a use case does any work, and accounting once it has an answer."""

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Return None to proceed, or the refusal to answer with.

        Checked in this order, against `ENTRY_POINTS[ctx.tool]`: the client is not suspended
        (`client_suspended`); its kind is one the entry point's mount serves and its key opens
        the scope (`scope_missing`); and, when `charge` is True, its rate bucket has a token
        (`rate_limited`, with `detail.retry_after_s`). An adapter has normally checked all of
        this already; this check is the one that counts.

        Pass `charge=False` ONLY for a call that carries a challenge id, and then call `charge`
        the moment the challenge ledger refuses that id: a retry is free only while it really is
        the retry of a pending challenge.
        """
        ...

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        """Take the token `admit(charge=False)` let the call off. Returns like `admit`.

        Called when a supposed retry turned out not to be one (unknown, expired, mismatched or
        exhausted challenge), so that replaying a stale confirmation state is never a way around
        the rate limit. None means the token was taken and the caller answers with the challenge
        error; an envelope means the bucket is empty and IT is the answer.
        """
        ...

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
    ) -> ToolEnvelope:
        """Account for a finished call and return `envelope` unchanged.

        Writes the TOOL_CALL audit record, the `tool.call.finished` log line and the call metrics.
        `started` is the `Clock.monotonic()` reading taken when the use case began. `tainted` is
        what the taint ledger answered for this turn (the SERVER's view), when the use case asked
        it. `text` is what the person said, when the tool carries it; it is stored under the
        retention rule of `audit_text` and is never logged.

        A resource read has no envelope of its own: it is concluded with `ToolEnvelope.ok()`, or
        with the refusal its `ResourceRefusedError` carries. That envelope is accounting only and
        is never sent.

        Two things keep the audit log from being flooded. An entry point whose spec says
        `audited=False` (the 30-second polls) writes no record for an `ok` answer. And repeated
        `rate_limited` refusals of one client and bucket are coalesced into one record a minute,
        carrying `count`. Metrics always count every call.

        Never raises: a failed audit write here is logged at `error` and counted, and the answer
        stands.
        """
        ...
