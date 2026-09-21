"""The three context resources: accounted for like a tool call, whether served or not."""

from __future__ import annotations

import pytest

from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.resources import ContextDocument
from haso_house.ports.application import ResourceRefusedError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import ReadSource
from haso_house.testing.builders import call_context, voice_client
from haso_house.testing.elm_cottage import Elm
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


async def test_a_served_read_is_concluded_with_ok_under_the_resources_own_name() -> None:
    rig = build_read_rig()

    for document in ContextDocument:
        await rig.service.context_document(READ, document)

    assert [(ctx.tool, charge) for ctx, charge in rig.guard.admitted] == [
        (EntryPoint.RESOURCE_CONTEXT, True)
    ] * 3
    assert [done.envelope for done in rig.guard.concluded] == [ToolEnvelope.ok()] * 3
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.RESOURCE_CONTEXT] * 3


@pytest.mark.parametrize(
    "reason", [ReasonCode.SCOPE_MISSING, ReasonCode.CLIENT_SUSPENDED, ReasonCode.RATE_LIMITED]
)
@pytest.mark.parametrize("document", list(ContextDocument))
async def test_a_refused_read_is_concluded_with_the_refusal_and_raises_its_reason(
    document: ContextDocument, reason: ReasonCode
) -> None:
    rig = build_read_rig()
    rig.guard.refusal = ToolEnvelope.because(reason)

    with pytest.raises(ResourceRefusedError) as refused:
        await rig.service.context_document(READ, document)

    assert refused.value.reason is reason
    assert [done.envelope for done in rig.guard.concluded] == [rig.guard.refusal]
    assert rig.view.taken == 0, "a refused read looked at the house"


async def test_a_refusal_without_a_reason_still_refuses() -> None:
    rig = build_read_rig()
    rig.guard.refusal = ToolEnvelope.ok()  # a guard gone wrong: it refuses, and cannot say why

    with pytest.raises(ResourceRefusedError) as refused:
        await rig.service.context_document(READ, ContextDocument.PERSONA)

    assert refused.value.reason is ReasonCode.SCOPE_MISSING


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


async def test_a_resource_read_is_admitted_as_one_whatever_the_adapter_wrote() -> None:
    rig = build_read_rig()

    await rig.service.context_document(as_kitchen(EntryPoint.ACT), ContextDocument.QUIRKS)

    assert [ctx.tool for ctx, _ in rig.guard.admitted] == [EntryPoint.RESOURCE_CONTEXT]
    assert [done.ctx.tool for done in rig.guard.concluded] == [EntryPoint.RESOURCE_CONTEXT]


async def test_only_the_map_is_a_read_of_the_house_and_it_is_logged_as_one() -> None:
    rig = build_read_rig()
    readable = len(rig.view.snapshot().entities) - len(rig.policy.unreadable)

    for document in ContextDocument:
        await rig.service.context_document(READ, document)

    (answered,) = rig.telemetry.events_named(LogEvent.READS_ANSWERED)
    assert dict(answered.fields) == {
        "kind": None,
        "entities": readable,
        "source": ReadSource.MIRROR,
    }
