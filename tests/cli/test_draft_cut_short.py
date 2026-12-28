"""A drafted clients.yaml that lost its end: its key opens nothing the whole file does not.

A full disk or a power cut ends a file anywhere, and one that ends between two lines can load: the
server cannot tell it from a whole one. So `keys:` is the last line of an entry, and an entry cut
short has no key instead of a key without its limits.
"""

from __future__ import annotations

from tests.cli.conftest import CommandLine
from tests.cli.drafts import drafted, keys_that_open_more_when_cut, switched_on, with_a_key


async def test_a_clients_file_cut_short_gives_its_key_nothing_the_whole_file_does_not(
    haso: CommandLine,
) -> None:
    text = ((await drafted(haso, "--room", "kitchen")) / "clients.yaml").read_text()
    line = (await haso("keygen")).out.splitlines()[-1]

    assert "\n#      shared:" in text, "the draft offers something to switch on under `key_alone`"
    for edited in (with_a_key(text, line), switched_on(with_a_key(text, line))):
        assert keys_that_open_more_when_cut(edited) == []
