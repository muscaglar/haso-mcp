"""What `lint` says of a plug that is shown as a light: two entities of one switch, one label."""

from __future__ import annotations

import pytest

from haso_house.testing import make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

LABEL = ("critical_power",)
PLUG = "device-freezer-plug"


@pytest.mark.parametrize(
    ("platform", "device_id", "labels", "warned"),
    [
        ("switch_as_x", PLUG, (), True),
        ("switch_as_x", PLUG, LABEL, False),  # as it is once the DEVICE carries the label
        ("switch_as_x", "device-other-plug", (), False),
        ("switch_as_x", None, (), False),
        ("hue", PLUG, (), False),  # the plug's own indicator light is no second switch
    ],
    ids=["unprotected", "labelled", "another-device", "no-device", "a-light-of-its-own"],
)
async def test_lint_warns_of_a_light_that_is_a_critical_switch_by_another_name(
    haso: CommandLine, platform: str, device_id: str | None, labels: tuple[str, ...], warned: bool
) -> None:
    switch = make_entity("switch.freezer_plug", area="kitchen", labels=LABEL, device_id=PLUG)
    light = make_entity(
        "light.freezer_plug", area="kitchen", platform=platform, labels=labels, device_id=device_id
    )
    haso.house.add_entity(switch, "on")
    haso.house.add_entity(light, "on")

    ended = await haso("lint")

    about = [line for line in ended.out.splitlines() if "light.freezer_plug" in line]
    assert ended.code == cli.EXIT_OK
    assert about == (
        [
            "warning: light.freezer_plug: a switch shown as a light, on the device of "
            "switch.freezer_plug, which is labelled critical_power while this is not: "
            "label the device, or this too if it is the same switch"
        ]
        if warned
        else []
    )
