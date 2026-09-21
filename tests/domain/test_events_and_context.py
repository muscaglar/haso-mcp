from __future__ import annotations

from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import EventOrigin
from haso_house.domain.house_events import LinkDownReason, RegistryKind
from haso_house.testing.builders import call_context, voice_client


def test_a_call_context_carries_the_principal_and_has_no_room_for_a_speaker() -> None:
    context = call_context(voice_client(), EntryPoint.ACT)

    assert context.client.area == "kitchen"
    assert context.claims.wake_word
    assert not {name for name in CallContext.__dataclass_fields__ if "speaker" in name}


def test_the_event_vocabularies_are_bounded() -> None:
    assert {origin.value for origin in EventOrigin} == {"local", "remote"}
    assert {kind.value for kind in RegistryKind} == {"entity", "device", "area", "label"}
    assert "auth_rejected" in {reason.value for reason in LinkDownReason}
