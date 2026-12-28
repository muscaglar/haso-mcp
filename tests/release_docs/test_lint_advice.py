"""What the two guides tell a newcomer to wait for from `lint`, tried on the drafts of `init`.

The README and the walkthrough say after every edit "run lint until ...". What stands there has to
be reached by somebody who has edited nothing yet, or he looks for a fault that is not there.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from haso_mcp.app import cli
from tests.cli.conftest import CommandLine
from tests.cli.drafts import drafted, server_on

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
GUIDES = ("README.md", "docs/walkthrough.html")
SETTING = "soft_confirm.when_media_playing"


def _advice(guide: str) -> str:
    """The one paragraph or step that says what to do after every edit, without its marks."""
    parts = re.split(r"</?p>|\n\n|\n(?=\d+\. )", (REPO / guide).read_text(encoding="utf-8"))
    (advice,) = [part for part in parts if "After every edit run" in part]
    return " ".join(re.sub(r"<[^>]+>|`", "", advice).split())


async def test_fresh_drafts_give_what_the_guides_wait_for_and_the_one_warning_they_name(
    tmp_path: Path,
) -> None:
    haso = CommandLine(tmp_path)
    environ = server_on(haso, out := await drafted(haso))
    policy = out / "policy.yaml"

    fresh = await haso("lint", environ=environ)
    policy.write_text(f"{policy.read_text()}\nsoft_confirm: {{when_media_playing: false}}\n")
    switched_off = await haso("lint", environ=environ)

    assert (fresh.code, switched_off.code) == (cli.EXIT_OK, cli.EXIT_OK)
    *warned, last = fresh.out.splitlines()
    assert last.startswith("no problems found: ")
    ours = [line for line in warned if not line.startswith("warning: cover.")]  # the house's own
    assert [line.split()[1] for line in ours] == [SETTING], "the guides name one: tell them"
    left = [line for line in warned if line not in ours]
    assert switched_off.out.splitlines() == [*left, last], "as they promise of `false`"


@pytest.mark.parametrize("guide", GUIDES)
def test_a_guide_waits_for_the_last_line_of_lint_and_names_what_may_stay(guide: str) -> None:
    advice = _advice(guide)

    assert "until its last line says no problems found" in advice
    assert SETTING in advice and "the voice node, which does not send media_playing yet" in advice
    assert "A cover without a device class may stay" in advice
    assert "clean" not in advice, "a warning is not a fault, and one stands from the start"
