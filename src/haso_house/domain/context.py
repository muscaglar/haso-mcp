"""The call context: everything an application service needs to know about who is calling."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from haso_house.domain.clients import Client
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import RequestId
from haso_house.domain.turn import TurnClaims


@dataclass(frozen=True, slots=True)
class CallContext:
    """One authenticated call, as the adapter hands it to an application service.

    The adapter builds it after authentication and before any argument is looked at. It carries
    no transport object, so the application services stay protocol-agnostic. Speaker identity is
    deliberately absent: it is a personalisation hint and no decision may depend on it.

    Attributes:
        request_id: Minted by the adapter; bound to every log line and audit record.
        client: The authenticated principal, looked up from the key, never from an argument.
        tool: The tool being called.
        claims: The turn claims from `_meta`; `TurnClaims.untrusted()` when absent or malformed.
        received_at: When the adapter accepted the request (UTC).
    """

    request_id: RequestId
    client: Client
    tool: EntryPoint
    claims: TurnClaims
    received_at: datetime
