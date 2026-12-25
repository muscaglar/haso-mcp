"""`haso-mcp keys list` and `haso-mcp keys give-back`: the keys that were taken out, for the owner.

The server lets no later clients.yaml revive a key that an earlier one took away
(`haso_house.keys.KeyMemory`). Whoever took one out by mistake undoes it here, on the machine and
as the service's user: no clients file can, which is the point. Offline, as `scenes` is. Neither
prints a hash. Exit 0, 1 when there is nothing to give back, 2 when the file cannot be read or
written.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from datetime import UTC

from haso_house.domain import ClientId
from haso_house.keys import KEY_MEMORY_FILE, TakenOut, give_back, read_known_keys
from haso_mcp.app.scene_commands import Invocation
from haso_mcp.app.startup import writable_by_the_server

_NOTHING_TO_GIVE_BACK = 1


def configure_keys(parser: argparse.ArgumentParser) -> None:
    """Give `keys` its two actions: `list` and `give-back ID ...`."""
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser("list", help="every client a key was taken out of: how many, when")
    giving = actions.add_parser(
        "give-back", help="let keys that were taken out by mistake work again, if the file has them"
    )
    giving.add_argument("clients", metavar="ID", nargs="+", help="the id of a client")


async def keys_command(call: Invocation) -> int:
    """Carry out `keys list` or `keys give-back`. A `KeyMemoryError` rises to the caller."""
    settings = call.settings()
    if call.args.action == "list":
        path = settings.data_dir / KEY_MEMORY_FILE
        known = read_known_keys(path)
        if known is None:  # a wrong `data_dir` must not read like nothing taken out
            call.err.write(
                f"haso-mcp: there is no {path}: no server has loaded clients.yaml here\n"
            )
        else:
            call.out.writelines(_lines(known.taken_out.values()))
        return 0
    clients = frozenset(ClientId(written) for written in call.args.clients)
    forgotten = give_back(writable_by_the_server(settings, KEY_MEMORY_FILE), clients)
    if not forgotten:
        call.err.write("haso-mcp: no key was taken out of a client of that id\n")
        return _NOTHING_TO_GIVE_BACK
    keys = "1 key" if forgotten == 1 else f"{forgotten} keys"
    call.out.write(
        f"{keys} given back. A server that runs takes it in with: sudo systemctl reload haso-mcp\n"
    )
    return 0


def _lines(taken_out: Iterable[TakenOut]) -> Iterable[str]:
    for gone in sorted(taken_out, key=lambda each: (each.at, each.client_id)):
        when = f"{gone.at.astimezone(UTC):%Y-%m-%d %H:%M}"
        by = f"by the file with serial {gone.serial}"
        yield f"{gone.client_id}  a key taken out {when} UTC, {by}\n"
