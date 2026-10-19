"""The four context resources: what each says, to whom, and what those of the house never say.

What the vocabulary lists, and in which order, is in `test_vocabulary.py`. That a read is accounted
for like a tool call, served or refused, is in `test_admission_and_telemetry.py`.
"""

from __future__ import annotations

import pytest

from haso_house.domain import ContextDocument, EntryPoint, ReasonCode, ToolEnvelope
from haso_house.ports import LogEvent, ResourceRefusedError
from haso_house.testing import Elm
from tests.usecases_reads_node.rig import PERSONA, QUIRKS, as_kitchen, build_read_rig

READ = as_kitchen(EntryPoint.RESOURCE_CONTEXT)
OF_THE_HOUSE = [ContextDocument.HOUSE_MAP, ContextDocument.VOCABULARY]
"""The documents built from the mirror, for one caller: what it may read, and nothing else."""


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


@pytest.mark.parametrize("document", OF_THE_HOUSE)
async def test_a_document_of_the_house_never_mentions_what_the_caller_may_not_read(
    document: ContextDocument,
) -> None:
    rig = build_read_rig()

    served = await rig.service.context_document(READ, document)

    assert rig.policy.unreadable, "the scripted policy hides something"
    for hidden in rig.policy.unreadable:
        assert hidden not in served
    for never in (Elm.front_door, "camera.driveway", "device_tracker.resident_phone", "Study"):
        assert never not in served
    assert "Kitchen" in served, "an empty document would pass the checks above for nothing"


@pytest.mark.parametrize("document", OF_THE_HOUSE)
async def test_a_document_of_an_unsynced_house_is_a_failed_read_and_never_a_placeholder(
    document: ContextDocument,
) -> None:
    rig = build_read_rig()
    rig.view.replace(None)

    with pytest.raises(ResourceRefusedError) as failed:
        await rig.service.context_document(READ, document)
    persona = await rig.service.context_document(READ, ContextDocument.PERSONA)

    assert failed.value.reason is ReasonCode.HOUSE_NOT_SYNCED, (
        "a text served as the map would be quoted to a model as the map, and an empty vocabulary"
        " would clear the names a node spells by"
    )
    assert persona == PERSONA, "the owner's texts do not depend on the house"
    assert [done.envelope for done in rig.guard.concluded] == [
        ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED),
        ToolEnvelope.ok(),
    ]
    assert rig.telemetry.events_named(LogEvent.READS_ANSWERED) == [], "nothing was answered"
