"""`haso-mcp keys`: which clients.yaml is in force, and the keys that were taken out, for the owner.

`in-force` is for whoever just took a lost phone's key away. A file that does not load leaves the
one before it in force, lost key included, and an owner who looks at the file alone would not know.

The server lets no later clients.yaml revive a key that an earlier one took away
(`haso_house.keys.KeyMemory`). `list` names those, and `give-back` undoes a mistake, on the machine
and as the service's user: no clients file can, which is the point.

Offline, as `scenes` is, and none prints a hash. Exit 0; 1 when the file on disk is not the one in
force, or when there is nothing to give back; 2 when a file cannot be read or written.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from haso_house.audit import AUDIT_FILE, read_audit_since
from haso_house.domain import AuditEvent, AuditRecord, ClientId
from haso_house.keys import KEY_MEMORY_FILE, TakenOut, YamlKeySource, give_back, read_known_keys
from haso_house.ports import KeySourceError
from haso_mcp.app.scene_commands import Invocation
from haso_mcp.app.startup import writable_by_the_server
from haso_mcp.config import Settings

_NOT_IN_FORCE = 1
_NOTHING_TO_GIVE_BACK = 1
_UNREADABLE = 2

_ONE_DAY = timedelta(days=1)
_EVER = datetime.min.replace(tzinfo=UTC)


def configure_keys(parser: argparse.ArgumentParser) -> None:
    """Give `keys` its three actions: `in-force`, `list` and `give-back ID ...`."""
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser(
        "in-force",
        help="which clients.yaml is in force: its serial, and whether the file on disk has it",
    )
    actions.add_parser("list", help="every client a key was taken out of: how many, when")
    giving = actions.add_parser(
        "give-back", help="let keys that were taken out by mistake work again, if the file has them"
    )
    giving.add_argument("clients", metavar="ID", nargs="+", help="the id of a client")


async def keys_command(call: Invocation) -> int:
    """Carry out one of the three. A `KeyMemoryError` or `AuditReadError` rises to the caller."""
    settings = call.settings()
    if call.args.action == "in-force":
        return await _in_force(call, settings)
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


async def _in_force(call: Invocation, settings: Settings) -> int:
    trail = settings.data_dir / AUDIT_FILE
    now = call.clock.now()
    # Mostly asked just after an edit: then the whole trail, months of it, need not be read.
    loaded = _last_loaded(trail, now - _ONE_DAY) or _last_loaded(trail, _EVER)
    if loaded is None:  # a wrong `data_dir` must not read like nothing in force
        call.err.write(f"haso-mcp: no record of a loaded clients.yaml in {trail}: not known\n")
        return _UNREADABLE
    when = f"{loaded.at.astimezone(UTC):%Y-%m-%d %H:%M}"
    call.out.write(f"in force: serial {loaded.serial}, loaded {when} UTC\n")
    source = call.overrides.key_source or YamlKeySource(settings.clients_file)
    try:
        on_disk = (await source.load()).serial
    except KeySourceError as error:
        call.err.write(
            f"haso-mcp: {error}\nhaso-mcp: while that file does not load, serial {loaded.serial} "
            "stays in force, with every key in it\n"
        )
        return _UNREADABLE
    if on_disk != loaded.serial:
        call.out.write(
            f"NOT in force: the clients.yaml on disk, which has serial {on_disk}. A server that "
            "runs loads it within seconds; if not, its log says why (keys.load.failed)\n"
        )
        return _NOT_IN_FORCE
    call.out.write(
        f"the clients.yaml on disk has serial {on_disk} too. An edit that left the serial as it "
        "was cannot be told from the one before it\n"
    )
    return 0


def _last_loaded(trail: Path, since: datetime) -> AuditRecord | None:
    """The newest record of a server that took a clients.yaml in, in the order they were written."""
    records = reversed(read_audit_since(trail, since).records)
    return next((each for each in records if each.event is AuditEvent.CLIENTS_LOADED), None)


def _lines(taken_out: Iterable[TakenOut]) -> Iterable[str]:
    for gone in sorted(taken_out, key=lambda each: (each.at, each.client_id)):
        when = f"{gone.at.astimezone(UTC):%Y-%m-%d %H:%M}"
        by = f"by the file with serial {gone.serial}"
        yield f"{gone.client_id}  a key taken out {when} UTC, {by}\n"
