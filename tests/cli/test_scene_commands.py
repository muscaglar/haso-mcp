"""`haso-mcp scenes list` and `scenes delete`: the owner's view of the agent scenes, offline.

What a house's dashboard runs as the server's user, with no language model in between: the list as
text or JSON, and a deletion, which the server's own audit trail is told of by the scene's id.
"""

from __future__ import annotations

import json
from pathlib import Path

from haso_house.domain import (
    AgentScene,
    AreaId,
    AuditEvent,
    AuditKind,
    ClientId,
    EntityRef,
    LightLook,
    SceneId,
    SceneLight,
)
from haso_house.scene_store import SCENES_FILE, read_scenes
from haso_house.testing import ELM_EPOCH
from tests.cli.conftest import CommandLine

LAMP = EntityRef("light", "hue", "elm-lounge-lamp")
CEILING = EntityRef("light", "hue", "elm-lounge-ceiling")
MIB = 1024 * 1024


def scene(name: str, scene_id: str, *lights: SceneLight) -> AgentScene:
    held = lights or (SceneLight(LAMP, True, LightLook(30.0)), SceneLight(CEILING, False))
    return AgentScene(
        SceneId(scene_id), name, AreaId("lounge"), held, ELM_EPOCH, ClientId("lounge-node")
    )


def write_scenes(root: Path, *scenes: AgentScene) -> Path:
    path = root / SCENES_FILE
    listed = [kept.to_wire() for kept in scenes]
    path.write_text(json.dumps({"format": 1, "scenes": listed}), encoding="utf-8")
    return path


async def test_the_list_says_each_scene_with_its_room_lights_time_and_client(
    haso: CommandLine,
) -> None:
    write_scenes(
        haso.root, scene("date night", "sc-1"), scene("reading", "sc-2", SceneLight(LAMP, False))
    )

    ended = await haso("scenes", "list")

    assert ended.code == 0
    assert ended.out.splitlines() == [
        'sc-1  "date night"  lounge  2 lights  saved 2026-03-02 08:00 UTC by lounge-node',
        'sc-2  "reading"  lounge  1 light  saved 2026-03-02 08:00 UTC by lounge-node',
    ]
    assert ended.err == ""


async def test_the_list_as_json_is_what_a_dashboard_reads(haso: CommandLine) -> None:
    write_scenes(haso.root, scene("date night", "sc-1"))

    ended = await haso("scenes", "list", "--json")

    assert ended.code == 0
    assert json.loads(ended.out) == {
        "scenes": [
            {
                "id": "sc-1",
                "name": "date night",
                "area": "lounge",
                "lights": 2,
                "saved_at": "2026-03-02T08:00:00+00:00",
                "saved_by": "lounge-node",
            }
        ]
    }


async def test_with_no_scenes_file_the_list_is_empty_and_says_where_it_looked(
    haso: CommandLine,
) -> None:
    text = await haso("scenes", "list")
    as_json = await haso("scenes", "list", "--json")

    assert (text.code, text.out) == (0, "")
    assert str(haso.root / SCENES_FILE) in text.err
    assert json.loads(as_json.out) == {"scenes": []}
    assert as_json.err == ""


async def test_a_deletion_leaves_the_rest_and_is_put_on_the_servers_trail(
    haso: CommandLine,
) -> None:
    path = write_scenes(haso.root, scene("date night", "sc-1"), scene("reading", "sc-2"))

    ended = await haso("scenes", "delete", "sc-1")

    assert (ended.code, ended.out) == (0, "deleted sc-1\n")
    assert read_scenes(path) == (scene("reading", "sc-2"),)
    (record,) = haso.audit.of_kind(AuditKind.SCENE)
    assert (record.event, record.scene_id, record.entity_count) == (AuditEvent.DELETED, "sc-1", 2)
    assert record.client_id is None, "whoever ran the command as the server's user"
    assert "date night" not in str(record.to_wire())


async def test_an_id_no_scene_has_is_exit_one_and_changes_nothing(haso: CommandLine) -> None:
    path = write_scenes(haso.root, scene("date night", "sc-1"))
    before = path.read_bytes()

    ended = await haso("scenes", "delete", "sc-7")

    assert (ended.code, ended.out) == (1, "")
    assert ended.err == "haso-mcp: no agent scene has that id\n"
    assert path.read_bytes() == before
    assert not haso.audit.of_kind(AuditKind.SCENE)


async def test_a_file_that_is_no_scenes_file_is_exit_two_and_is_left_as_it_is(
    haso: CommandLine,
) -> None:
    path = haso.root / SCENES_FILE
    path.write_text('{"format": 1, "scenes": [{"name": "a private name', encoding="utf-8")

    listed = await haso("scenes", "list")
    deleted = await haso("scenes", "delete", "sc-1")

    assert (listed.code, deleted.code) == (2, 2)
    assert "a private name" not in listed.err + deleted.err
    assert path.read_text(encoding="utf-8").endswith("a private name")


async def test_a_deletion_whose_record_cannot_be_written_stands_and_says_so(
    haso: CommandLine,
) -> None:
    path = write_scenes(haso.root, scene("date night", "sc-1"))
    haso.audit.failing = True

    ended = await haso("scenes", "delete", "sc-1")

    assert (ended.code, ended.out) == (0, "deleted sc-1\n")
    assert "audit record was not written" in ended.err
    assert read_scenes(path) == ()


async def test_without_a_double_the_deletion_goes_to_the_audit_file_of_data_dir(
    haso: CommandLine,
) -> None:
    write_scenes(haso.root, scene("date night", "sc-1"))
    haso.audit_from_file = True

    ended = await haso("scenes", "delete", "sc-1")

    assert ended.code == 0
    (line,) = (haso.root / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line) | {"at": "-"} == {
        "at": "-",
        "kind": "scene",
        "event": "deleted",
        "entity_count": 2,
        "scene_id": "sc-1",
    }


async def test_a_deletion_rotates_the_trail_at_the_servers_own_budget_and_keeps_its_files(
    haso: CommandLine,
) -> None:
    # At its own defaults (50 MB, five files) the command would rotate a trail the server keeps
    # longer, and delete the files the server keeps beyond the fifth.
    write_scenes(haso.root, scene("date night", "sc-1"))
    haso.audit_from_file = True
    trail = haso.root / "audit.jsonl"
    trail.write_bytes(b"{}\n" * (MIB // 3 + 1))  # just over 1 MiB of older lines
    for number in range(1, 7):
        (haso.root / f"audit.{number}.jsonl").write_bytes(b"{}\n")
    budget = {"HASO_MCP_AUDIT_MAX_MB": "1", "HASO_MCP_AUDIT_KEEP_FILES": "7"}

    ended = await haso("scenes", "delete", "sc-1", environ=haso.environ() | budget)

    assert ended.code == 0
    (line,) = trail.read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["event"] == "deleted"
    assert (haso.root / "audit.1.jsonl").stat().st_size > MIB, "rotated at the server's 1 MB"
    kept = sorted(path.name for path in haso.root.glob("audit.*.jsonl"))
    assert kept == [f"audit.{number}.jsonl" for number in range(1, 8)], "and none deleted"
