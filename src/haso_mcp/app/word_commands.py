"""`haso-mcp forget-words ID`: what one client's people said leaves the audit trail at once.

The trail is a diary once a client is somebody's phone. On the machine and as the service's user:
the words and their digest go, and who did what to the house stays, which no client can edit. What
the client says from then on is kept again, for `audit_text_days` (`haso_mcp.app.words`).

Exit 0, 1 when no record of those clients holds words, 2 when the trail cannot be rewritten.
"""

from __future__ import annotations

import argparse

from haso_house.audit import AUDIT_FILE, forget_words
from haso_mcp.app.scene_commands import Invocation
from haso_mcp.app.startup import writable_by_the_server

_NOTHING_WAS_KEPT = 1


def configure_forget_words(parser: argparse.ArgumentParser) -> None:
    """Give `forget-words` its one argument: the clients' ids."""
    parser.add_argument("clients", metavar="ID", nargs="+", help="the id of a client")


async def forget_words_command(call: Invocation) -> int:
    """Carry out `forget-words`. An `AuditWriteError` rises to the caller."""
    path = writable_by_the_server(call.settings(), AUDIT_FILE)
    clients = frozenset[str](call.args.clients)
    records = forget_words(path, clients=clients)
    if not records:  # an id nobody has must not read like a job done
        call.err.write(f"haso-mcp: no record of a client of that id holds words in {path}\n")
        return _NOTHING_WAS_KEPT
    told = "1 record holds" if records == 1 else f"{records} records hold"
    call.out.write(f"{told} no words any more. What was done, by whom and when, is still there.\n")
    return 0
