"""The three context resources: what each says, to whom, and what the map never mentions.

That a read is accounted for like a tool call, served or refused, is in
`test_admission_and_telemetry.py`.
"""

from __future__ import annotations

import pytest

from haso_house.domain import ContextDocument, EntryPoint, ReasonCode, ToolEnvelope
from haso_house.ports import LogEvent, ResourceRefusedError
from haso_house.testing import Elm, call_context, voice_client
from tests.usecases_reads_node.rig import PERSONA, QUIRKS, as_kitchen, build_read_rig

READ = as_kitchen(EntryPoint.RESOURCE_CONTEXT)


@pytest.mark.parametrize(
    ("document", "text"), [(ContextDocument.PERSONA, PERSONA), (ContextDocument.QUIRKS, QUIRKS)]
)
async def test_the_owner_written_documents_are_served_verbatim(
    document: ContextDocument, text: str
) -> None:
    rig = build_read_rig()

    served = await rig.service.context_document(READ, document)

    assert served == text
    assert rig.view.taken == 0, "an owner-written text needs no picture of the house"


async def test_the_map_names_the_callers_room_first_and_lists_what_it_may_read_by_area() -> None:
    rig = build_read_rig()

    served = await rig.service.context_document(READ, ContextDocument.HOUSE_MAP)

    lines = served.splitlines()
    assert lines[:3] == ["Your area: Kitchen", "Entities you may read, by area:", "Kitchen:"]
    assert "- light.kitchen_ceiling: Kitchen Ceiling" in lines
    assert lines.index("Kitchen:") < lines.index("Hallway:") < lines.index("Lounge:")
    assert lines.index("Lounge:") < lines.index("No area:"), "entities without an area come last"
    assert "- sensor.outdoor_temperature: Outdoor Temperature" in lines[lines.index("No area:") :]


async def test_the_map_never_mentions_what_the_caller_may_not_read() -> None:
    rig = build_read_rig()

    served = await rig.service.context_document(READ, ContextDocument.HOUSE_MAP)

    assert rig.policy.unreadable, "the scripted policy hides something"
    for hidden in rig.policy.unreadable:
        assert hidden not in served
    for never in (Elm.front_door, "camera.driveway", "device_tracker.resident_phone", "Study"):
        assert never not in served


async def test_the_callers_area_comes_from_its_key_even_when_the_mirror_does_not_know_it() -> None:
    rig = build_read_rig()
    shed_node = call_context(voice_client("shed-node", area="shed"), EntryPoint.RESOURCE_CONTEXT)

    served = await rig.service.context_document(shed_node, ContextDocument.HOUSE_MAP)

    assert served.splitlines()[0] == "Your area: shed"


async def test_the_map_of_an_unsynced_house_is_a_failed_read_and_never_a_placeholder() -> None:
    rig = build_read_rig()
    rig.view.replace(None)

    with pytest.raises(ResourceRefusedError) as failed:
        await rig.service.context_document(READ, ContextDocument.HOUSE_MAP)
    persona = await rig.service.context_document(READ, ContextDocument.PERSONA)

    assert failed.value.reason is ReasonCode.HOUSE_NOT_SYNCED, (
        "a text served as the map would be quoted to a model as the map"
    )
    assert persona == PERSONA, "the owner's texts do not depend on the house"
    assert [done.envelope for done in rig.guard.concluded] == [
        ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED),
        ToolEnvelope.ok(),
    ]
    assert rig.telemetry.events_named(LogEvent.READS_ANSWERED) == [], "nothing was answered"


async def test_the_map_is_served_again_once_the_house_has_synced() -> None:
    rig = build_read_rig()
    rig.view.replace(None)
    with pytest.raises(ResourceRefusedError):
        await rig.service.context_document(READ, ContextDocument.HOUSE_MAP)

    rig.sync()
    served = await rig.service.context_document(READ, ContextDocument.HOUSE_MAP)

    assert served.splitlines()[0] == "Your area: Kitchen"
