"""README's "Set it up on your house", done as it is written, on Elm Cottage.

A stranger pastes that block. So its commands run here in its order, with its own variables and
paths, and the one edit it asks for: the key's line in place of the `[]`.
"""

from __future__ import annotations

import re
import shlex
from fnmatch import fnmatch
from pathlib import Path

import pytest

from haso_house.keys import YamlKeySource
from haso_mcp.app import cli
from haso_mcp.config import Settings
from tests.cli.conftest import CommandLine

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
PROGRAM = ".venv/bin/haso-mcp"


def _typed() -> list[str]:
    """What the block has a person type, a line each, without its comments."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n## Set it up on your house", 1)[1]
    block = section.split("```sh\n", 1)[1].split("```", 1)[0]
    return [line for line in block.splitlines() if line and not line.startswith("#")]


def _store(line: str, clients: Path) -> None:
    drafted = clients.read_text(encoding="utf-8")
    assert drafted.count("    keys: []\n") == 1
    clients.write_text(drafted.replace("    keys: []\n", f"    keys:\n    {line}\n"))


async def test_the_block_a_stranger_pastes_sets_up_one_room_and_lints_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    haso = CommandLine(tmp_path, clients_from_file=True, policy_from_file=True)
    environ: dict[str, str] = {}
    printed: dict[str, str] = {}
    for line in _typed():
        if line.startswith("export "):
            name, _, value = line.removeprefix("export ").partition("=")
            environ[name] = value.replace("$PWD", str(tmp_path))
        elif line.startswith(PROGRAM):
            command, *rest = shlex.split(line.removeprefix(PROGRAM))
            printed[command] = ""
            if command == "serve":  # tests/app runs one
                continue
            ended = await haso(command, *rest, environ=environ)
            assert ended.code == cli.EXIT_OK, f"{line}: {ended.err}"
            printed[command] = ended.out
        elif "clients.yaml" in line:  # the editor
            _store(printed["keygen"].splitlines()[-1], Path(line.split()[-1]))

    assert list(printed) == ["init", "keygen", "lint", "reach", "serve"]
    assert set(environ) <= {f"HASO_MCP_{name.upper()}" for name in Settings.model_fields}
    assert "no problems found: 1 client" in printed["lint"]
    assert {line.split()[1] for line in printed["reach"].splitlines()} == {
        "light.bedroom_ceiling",
        "light.bedroom_lamp",
        "light.bedroom_wardrobe",
    }
    (entry,) = (await YamlKeySource(Path(environ["HASO_MCP_CLIENTS_FILE"])).load()).entries
    assert [key.sha256 for key in entry.keys] == re.findall(r"[0-9a-f]{64}", printed["keygen"])


def test_what_the_block_writes_is_ignored_by_git() -> None:
    ignored = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    typed = "\n".join(_typed())
    (drafts,) = re.findall(r"init --out (\S+)", typed)
    made = [*re.findall(r"^mkdir -p (.+)$", typed, re.MULTILINE)[0].split(), drafts]

    assert len(made) == 3
    assert all(any(fnmatch(f"{name}/", line) for line in ignored) for name in made), made
