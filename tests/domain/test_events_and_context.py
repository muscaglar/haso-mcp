from __future__ import annotations

from haso_house.domain import CallContext, EntryPoint, EventOrigin, LinkDownReason, RegistryKind
from haso_house.testing import call_context, voice_client


def test_a_call_context_carries_the_principal_and_has_no_room_for_a_speaker() -> None:
    context = call_context(voice_client(), EntryPoint.ACT)

    assert context.client.area == "kitchen"
    assert context.claims.wake_word
    assert not {name for name in CallContext.__dataclass_fields__ if "speaker" in name}


def test_the_event_vocabularies_are_bounded() -> None:
    assert {origin.value for origin in EventOrigin} == {"local", "remote"}
    assert {kind.value for kind in RegistryKind} == {"entity", "device", "area", "label"}
    assert "auth_rejected" in {reason.value for reason in LinkDownReason}
