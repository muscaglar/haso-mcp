"""`unmute` at the use case: what a run answers when a player that cannot mute was left out.

The engine leaves out a player whose volume nobody remembers (tests/policy_engine/
test_mute_by_volume.py); the answer names it in `detail.volume_unknown` and says so, because a
person who hears the TV come back and the speaker stay silent should hear why, and what to say.
Which volume `undo` of a mute sets back: tests/usecases_actuation/test_undo.py.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    EntityId,
    EnvelopeStatus,
    HouseService,
    IdempotencyKey,
    ReasonCode,
    TargetSelector,
)
from haso_house.testing import Elm
from haso_house.usecases.answers import say_volume_unknown
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final

SPEAKER = Elm.lounge_speaker
TV = EntityId("media_player.lounge_tv")
MUTE = HouseService.MEDIA_VOLUME_MUTE
UNMUTED = {"is_volume_muted": False}


def _unmute(*entity_ids: EntityId, key: str = "turn-1-call-1", dry_run: bool = False) -> ActRequest:
    selector = TargetSelector(entity_ids)
    return ActRequest(ActionKind.UNMUTE, selector, IdempotencyKey(key), dry_run=dry_run)


async def test_a_player_left_out_of_an_unmute_is_named_and_told_in_words() -> None:
    rig = Rig()
    rig.approves(TV, service=MUTE, data=UNMUTED, volume_unknown=(SPEAKER,))

    envelope = final(await rig.control.act(ctx(), _unmute(SPEAKER, TV), FIRST))

    assert envelope.status is EnvelopeStatus.OK
    assert envelope.say == say_volume_unknown(1)
    assert envelope.detail == {
        "changed": [TV],
        "failed": [],
        "replayed": False,
        "volume_unknown": [SPEAKER],
    }


@pytest.mark.parametrize(
    ("count", "say"),
    [
        (1, "Done, but I don't know what volume one of them was at. Tell me a volume."),
        (2, "Done, but I don't know what volume 2 of them were at. Tell me a volume."),
        (3, "Done, but I don't know what volume 3 of them were at. Tell me a volume."),
    ],
)
def test_the_words_say_how_many_players_and_never_which(count: int, say: str) -> None:
    assert say_volume_unknown(count) == say


async def test_an_unmute_that_left_no_player_out_is_a_silent_success() -> None:
    rig = Rig()
    rig.approves(TV, service=MUTE, data=UNMUTED)

    envelope = final(await rig.control.act(ctx(), _unmute(TV), FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    assert "volume_unknown" not in (envelope.detail or {})


async def test_a_run_that_also_failed_is_partial_and_still_names_the_player_left_out() -> None:
    rig = Rig()
    kitchen = Elm.kitchen_speaker  # it can mute
    rig.approves(TV, kitchen, service=MUTE, data=UNMUTED, volume_unknown=(SPEAKER,))
    rig.runner.failing = {TV}

    envelope = final(await rig.control.act(ctx(), _unmute(SPEAKER, TV, kitchen), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.PARTIAL,
        ReasonCode.SOME_CALLS_FAILED,
    )
    assert envelope.say == "I did some of that, but not everything responded."
    assert (envelope.detail or {})["volume_unknown"] == [SPEAKER]


async def test_a_dry_run_says_nothing_and_shows_which_player_would_be_left_out() -> None:
    rig = Rig()
    rig.approves(TV, service=MUTE, data=UNMUTED, volume_unknown=(SPEAKER,))

    envelope = final(await rig.control.act(ctx(), _unmute(SPEAKER, TV, dry_run=True), FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    detail = envelope.detail or {}
    assert (detail["volume_unknown"], detail["would_change"]) == ([SPEAKER], [TV])
    assert rig.runner.executed == []
