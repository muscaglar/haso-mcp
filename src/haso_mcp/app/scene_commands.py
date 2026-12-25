"""`haso-mcp scenes list` and `haso-mcp scenes delete`: the agent scenes, for their owner.

Offline, as `insights` is: the commands open the scenes file of `data_dir` and ask Home Assistant
nothing, so they work with the server stopped, and they take no key: they run as the service's
user, whose file it is (docs/RUNBOOK.md section 13). That is how a house's own dashboard lists and
deletes scenes with no language model in between. A deletion is put on the server's audit trail,
as a `scene / deleted` record that names the scene by its id. Standard output holds the answer and
nothing else: exit 0, 1 when no scene has the id given, 2 when the file cannot be read or written,
or when root would delete one in a directory that is the server's.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from datetime import UTC
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, TextIO

from haso_house.audit import AUDIT_FILE, JsonlAuditLog
from haso_house.domain import (
    AgentScene,
    AuditEvent,
    AuditKind,
    AuditRecord,
    JsonValue,
    SceneId,
)
from haso_house.ports import AuditWriteError, Clock, IdSource, Telemetry
from haso_house.scene_store import SCENES_FILE, delete_scene, read_scenes
from haso_mcp.app.container import Overrides
from haso_mcp.app.startup import writable_by_the_server
from haso_mcp.config import Settings

_NO_SUCH_SCENE = 1
_MIB = 1024 * 1024


class Invocation(Protocol):
    """What one run of the command line hands a command: its arguments and its outside world."""

    @property
    def args(self) -> argparse.Namespace:
        """The parsed command line."""
        ...

    @property
    def overrides(self) -> Overrides:
        """Doubles for the outside world; the audit sink is the one a command may use."""
        ...

    @property
    def out(self) -> TextIO:
        """Standard output: the answer, and nothing else."""
        ...

    @property
    def err(self) -> TextIO:
        """Standard error."""
        ...

    @property
    def clock(self) -> Clock:
        """When a deletion is put on the trail."""
        ...

    @property
    def ids(self) -> IdSource:
        """What names a request to Home Assistant."""
        ...

    @property
    def telemetry(self) -> Telemetry:
        """What the audit log reports a write it could not make through."""
        ...

    def settings(self, defaults: Mapping[str, Path] = MappingProxyType({})) -> Settings:
        """The validated settings; `defaults` for keys that nobody gave. Raises `ConfigError`."""
        ...


def configure_scenes(parser: argparse.ArgumentParser) -> None:
    """Give `scenes` its two actions: `list [--json]` and `delete ID`."""
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    listing = actions.add_parser("list", help="every scene: id, name, area, lights, when, by whom")
    listing.add_argument("--json", action="store_true", help="the same list as JSON")
    deleting = actions.add_parser("delete", help="delete one scene by the id `scenes list` shows")
    deleting.add_argument("scene_id", metavar="ID", help="the id of the scene")


async def scenes_command(call: Invocation) -> int:
    """Carry out `scenes list` or `scenes delete`. A `SceneStoreError` rises to the caller."""
    settings = call.settings()
    path = settings.data_dir / SCENES_FILE
    if call.args.action == "list":
        scenes = read_scenes(path)
        call.out.write(_as_json(scenes) if call.args.json else _as_text(scenes))
        if not scenes and not call.args.json:  # a wrong `data_dir` must not read like no scenes
            call.err.write(f"haso-mcp: no agent scene in {path}\n")
        return 0
    path = writable_by_the_server(settings, SCENES_FILE)
    gone = delete_scene(path, SceneId(call.args.scene_id))
    if gone is None:
        call.err.write("haso-mcp: no agent scene has that id\n")
        return _NO_SUCH_SCENE
    await _put_on_record(call, settings, gone)
    call.out.write(f"deleted {gone.scene_id}\n")
    return 0


async def _put_on_record(call: Invocation, settings: Settings, gone: AgentScene) -> None:
    """The deletion on the server's own trail, by the scene's id; never its name.

    The trail is rotated at the server's own budget (`audit_max_mb`, `audit_keep_files`), as
    `serve` rotates it: at the defaults instead, a deletion could delete history the server keeps.
    """
    sink = call.overrides.audit or JsonlAuditLog(
        settings.data_dir / AUDIT_FILE,
        call.telemetry,
        clock=call.clock,
        max_bytes=settings.audit_max_mb * _MIB,
        keep_files=settings.audit_keep_files,
    )
    record = AuditRecord(
        at=call.clock.now(),
        kind=AuditKind.SCENE,
        event=AuditEvent.DELETED,
        scene_id=gone.scene_id,
        entity_count=len(gone.lights),
    )
    try:
        await sink.record(record)
    except AuditWriteError:  # the file is written already: the deletion stands, and says so
        call.err.write("haso-mcp: the deletion stands, but its audit record was not written\n")


def _as_text(scenes: Sequence[AgentScene]) -> str:
    return "".join(
        f"{scene.scene_id}  {json.dumps(scene.name, ensure_ascii=False)}  {scene.area}  "
        f"{len(scene.lights)} light{'' if len(scene.lights) == 1 else 's'}  "
        f"saved {scene.saved_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC by {scene.saved_by}\n"
        for scene in scenes
    )


def _as_json(scenes: Sequence[AgentScene]) -> str:
    listed: list[JsonValue] = [
        {
            "id": scene.scene_id,
            "name": scene.name,
            "area": scene.area,
            "lights": len(scene.lights),
            "saved_at": scene.saved_at.isoformat(),
            "saved_by": scene.saved_by,
        }
        for scene in scenes
    ]
    return json.dumps({"scenes": listed}, ensure_ascii=False, indent=2) + "\n"
