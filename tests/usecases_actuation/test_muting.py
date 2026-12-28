"""What `unmute` sets back on a player that cannot mute: `MutedVolumes`, and its place on the path.

Policy plans a mute of such a player as a volume of 0 (tests/policy_engine/test_mute_by_volume.py);
the memory keeps the volume it had just before, which the next proposal carries to policy, and
says what it made of each run (`muting.remembered`). The same through the real server, Home
Assistant's side included: tests/e2e/test_mute_by_volume.py.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    ApprovedAction,
    DecisionId,
    EntityAction,
    EntityId,
    EntityState,
    EntryPoint,
    EnvelopeStatus,
    HaConnectionId,
    HouseService,
    HouseSnapshot,
    IdempotencyKey,
    JsonValue,
    PolicyHash,
    ProposedWork,
    RoutineId,
    RoutineRun,
    ServiceCall,
    TargetSelector,
    Tier,
)
from haso_house.ports import LogEvent, MutingOutcome
from haso_house.testing import (
    ELM_EPOCH,
    Elm,
    RecordingTelemetry,
    actuation_ref,
    approval_authority,
    kitchen_node,
    make_entity,
    make_state,
)
from haso_house.usecases import MutedVolumes
from haso_house.usecases.muting import MAX_MUTED_VOLUMES, volume_percent
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final

SPEAKER = Elm.lounge_speaker
OTHER = EntityId("media_player.study_speaker")
SET, MUTE = HouseService.MEDIA_VOLUME_SET, HouseService.MEDIA_VOLUME_MUTE
_K = ActionKind
_M = MutingOutcome


def house(**volumes: JsonValue) -> HouseSnapshot:
    """The players' states just before a run: `study_speaker=0.5` is a volume level of 0.5."""
    states = [
        make_state(f"media_player.{name}", "idle")
        if level is None
        else make_state(f"media_player.{name}", "idle", volume_level=level)
        for name, level in volumes.items()
    ]
    return HouseSnapshot.build(
        entities=(),
        areas=(),
        states=states,
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )


def work(kind: ActionKind, *entity_ids: EntityId) -> EntityAction:
    entities = tuple(make_entity(entity_id) for entity_id in entity_ids)
    return EntityAction(kind, entities)


def approved(*calls: tuple[HouseService, tuple[EntityId, ...], float | bool]) -> ApprovedAction:
    """What policy approved: one call per (service, targets, the volume level or the flag)."""
    _, minter = approval_authority()
    return minter.mint(
        decision_id=DecisionId("decision-1"),
        client_id=kitchen_node().client_id,
        tool=EntryPoint.ACT,
        tier=Tier.KEY_ALONE,
        calls=tuple(
            ServiceCall(
                service,
                ids,
                {"volume_level": data} if service is SET else {"is_volume_muted": data},
            )
            for service, ids, data in calls
        ),
        ref=actuation_ref(),
        policy_hash=PolicyHash("policy-hash-1"),
        approved_at=ELM_EPOCH,
        proof=None,
    )


def ran(
    memory: MutedVolumes,
    asked: ProposedWork,
    snapshot: HouseSnapshot,
    *ids: EntityId,
    level: float = 0.0,
    accepted: tuple[EntityId, ...] | None = None,
) -> Mapping[EntityId, float]:
    """A run of `asked` that sent `ids` the volume `level`; every call accepted unless said.

    Returns what the memory says this run kept.
    """
    action = approved((SET, ids, level))
    return memory.after_run(asked, action, snapshot, ids if accepted is None else accepted)


def fresh() -> tuple[MutedVolumes, RecordingTelemetry]:
    """An empty memory, and the telemetry it says what it made of each run to."""
    telemetry = RecordingTelemetry()
    return MutedVolumes(telemetry), telemetry


def said(telemetry: RecordingTelemetry) -> list[tuple[object, object]]:
    """Each `muting.remembered` line, oldest first: its outcome and how many players had it."""
    lines = telemetry.events_named(LogEvent.MUTING_REMEMBERED)
    return [(line.fields["outcome"], line.fields["entity_count"]) for line in lines]


# ------------------------------------------------------------------------------------ the volume


@pytest.mark.parametrize(
    ("level", "percent"),
    [
        (0.25, 25.0),
        (0.333, 33.3),  # one decimal, as `undo` reads a volume
        (1, 100.0),
        (0, 0.0),
        (None, None),  # no volume said: a player that is off, for one
        (True, None),
        ("0.5", None),
        (math.nan, None),
        (math.inf, None),
        (1.5, None),  # no level Home Assistant takes, so none to set back
        (-0.1, None),
    ],
)
def test_a_volume_is_read_in_percent_as_set_volume_takes_it(
    level: JsonValue, percent: float | None
) -> None:
    attributes: dict[str, JsonValue] = {} if level is None else {"volume_level": level}

    assert volume_percent(EntityState(SPEAKER, "idle", ELM_EPOCH, ELM_EPOCH, attributes)) == percent


# ------------------------------------------------------------------------------------ the memory


def test_a_mute_keeps_the_volume_each_player_had_just_before() -> None:
    memory, telemetry = fresh()

    before = house(lounge_speaker=0.25, study_speaker=0.5)

    kept = ran(memory, work(_K.MUTE, SPEAKER, OTHER), before, SPEAKER, OTHER)

    assert memory.remembered() == {SPEAKER: 25.0, OTHER: 50.0}
    assert kept == {SPEAKER: 25.0, OTHER: 50.0}  # what an undo of this mute sets back
    assert said(telemetry) == [(_M.KEPT, 2)]


def test_what_policy_is_given_is_a_copy_that_never_moves() -> None:
    memory, _ = fresh()
    ran(memory, work(_K.MUTE, SPEAKER), house(lounge_speaker=0.25), SPEAKER)
    given = memory.remembered()

    ran(memory, work(_K.UNMUTE, SPEAKER), house(lounge_speaker=0.0), SPEAKER, level=0.25)

    assert given == {SPEAKER: 25.0}
    assert memory.remembered() == {}
    with pytest.raises(TypeError):
        given[SPEAKER] = 60.0  # type: ignore[index]  # read-only, as policy must find it


def test_a_mute_of_a_player_at_0_already_keeps_what_was_kept() -> None:
    memory, telemetry = fresh()
    ran(memory, work(_K.MUTE, SPEAKER), house(lounge_speaker=0.25), SPEAKER)

    kept = ran(memory, work(_K.MUTE, SPEAKER), house(lounge_speaker=0.0), SPEAKER)

    assert memory.remembered() == {SPEAKER: 25.0}
    assert kept == {}  # this mute changed nothing: nothing for its undo to set back
    assert said(telemetry) == [(_M.KEPT, 1), (_M.ALREADY_MUTED, 1)]


@pytest.mark.parametrize("snapshot", [house(lounge_speaker=None), house()])
def test_a_mute_of_a_player_whose_volume_is_unknown_forgets_it(snapshot: HouseSnapshot) -> None:
    memory, telemetry = fresh()
    ran(memory, work(_K.MUTE, SPEAKER), house(lounge_speaker=0.25), SPEAKER)

    kept = ran(memory, work(_K.MUTE, SPEAKER), snapshot, SPEAKER)

    assert memory.remembered() == kept == {}
    assert said(telemetry) == [(_M.KEPT, 1), (_M.NO_VOLUME, 1)]


@pytest.mark.parametrize(
    "asked",
    [
        work(_K.UNMUTE, SPEAKER),
        work(_K.SET_VOLUME, SPEAKER),
        RoutineRun(RoutineId("goodnight")),  # whatever the work: a volume this server sent
    ],
    ids=["unmute", "set_volume", "another"],
)
def test_any_other_volume_this_server_sets_forgets_it(asked: ProposedWork) -> None:
    memory, telemetry = fresh()
    before = house(lounge_speaker=0.25, study_speaker=0.5)
    ran(memory, work(_K.MUTE, SPEAKER, OTHER), before, SPEAKER, OTHER)

    kept = ran(memory, asked, house(lounge_speaker=0.0), SPEAKER, level=0.25)

    assert memory.remembered() == {OTHER: 50.0}
    assert kept == {}
    assert said(telemetry) == [(_M.KEPT, 2), (_M.FORGOTTEN, 1)]


def test_a_volume_sent_to_a_player_of_which_nothing_was_kept_says_nothing() -> None:
    memory, telemetry = fresh()

    ran(memory, work(_K.SET_VOLUME, SPEAKER), house(lounge_speaker=0.3), SPEAKER, level=0.2)

    assert memory.remembered() == {}
    assert said(telemetry) == []


def test_only_a_player_whose_call_was_accepted_changes() -> None:
    memory, telemetry = fresh()
    before = house(lounge_speaker=0.25, study_speaker=0.5)
    ran(memory, work(_K.MUTE, OTHER), before, OTHER)

    ran(memory, work(_K.MUTE, SPEAKER), before, SPEAKER, accepted=())
    ran(memory, work(_K.UNMUTE, OTHER), house(study_speaker=0.0), OTHER, level=0.5, accepted=())

    assert memory.remembered() == {OTHER: 50.0}
    assert said(telemetry) == [(_M.KEPT, 1)]  # the runs whose calls failed changed nothing


def test_a_call_that_may_have_arrived_counts_for_a_mute_and_for_no_other_volume() -> None:
    memory, _ = fresh()
    mute, before = approved((SET, (SPEAKER,), 0.0)), house(lounge_speaker=0.25)
    unmute, muted = approved((SET, (SPEAKER,), 0.25)), house(lounge_speaker=0.0)

    kept = memory.after_run(work(_K.MUTE, SPEAKER), mute, before, (), (SPEAKER,))
    memory.after_run(work(_K.UNMUTE, SPEAKER), unmute, muted, (), (SPEAKER,))
    hung_up = memory.hung_up(work(_K.UNMUTE, SPEAKER), unmute, muted)

    assert kept == memory.remembered() == {SPEAKER: 25.0}, "the player may be silent: keep it"
    assert hung_up is None, "only its end tells"


def test_a_player_that_can_mute_is_sent_volume_mute_and_nothing_is_kept() -> None:
    memory, _ = fresh()
    action = approved((MUTE, (Elm.kitchen_speaker,), True), (SET, (SPEAKER,), 0.0))

    memory.after_run(
        work(_K.MUTE, SPEAKER, Elm.kitchen_speaker),
        action,
        house(lounge_speaker=0.25, kitchen_speaker=0.3),
        (SPEAKER, Elm.kitchen_speaker),
    )

    assert memory.remembered() == {SPEAKER: 25.0}


def test_it_keeps_64_players_and_drops_the_one_muted_longest_ago() -> None:
    memory, telemetry = fresh()
    players = [EntityId(f"media_player.speaker_{n}") for n in range(MAX_MUTED_VOLUMES + 1)]
    levels = {f"speaker_{n}": 0.5 for n in range(MAX_MUTED_VOLUMES + 1)}
    first, second, *_ = players
    for player in players[:MAX_MUTED_VOLUMES]:
        ran(memory, work(_K.MUTE, player), house(**levels), player)
    ran(memory, work(_K.MUTE, first), house(**levels), first)  # muted again: the newest now
    assert _M.DROPPED not in {outcome for outcome, _ in said(telemetry)}

    ran(memory, work(_K.MUTE, players[-1]), house(**levels), players[-1])

    kept = memory.remembered()
    assert MAX_MUTED_VOLUMES == 64
    assert len(kept) == 64
    assert first in kept
    assert second not in kept
    assert said(telemetry)[-2:] == [(_M.KEPT, 1), (_M.DROPPED, 1)]


def test_a_run_says_each_of_its_outcomes_once_in_a_fixed_order() -> None:
    memory, telemetry = fresh()
    third = EntityId("media_player.porch_speaker")
    ran(memory, work(_K.MUTE, OTHER), house(study_speaker=0.5), OTHER)
    before = house(lounge_speaker=None, study_speaker=0.0, porch_speaker=0.4)

    kept = ran(memory, work(_K.MUTE, SPEAKER, OTHER, third), before, SPEAKER, OTHER, third)

    assert kept == {third: 40.0}
    assert memory.remembered() == {OTHER: 50.0, third: 40.0}
    # Never an entity id: an outcome, and how many players had it.
    assert said(telemetry) == [
        (_M.KEPT, 1),
        (_M.KEPT, 1),
        (_M.ALREADY_MUTED, 1),
        (_M.NO_VOLUME, 1),
    ]


# ------------------------------------------------------------------------- on the actuation path


def _request(kind: ActionKind, key: str = "turn-1-call-1", *, dry_run: bool = False) -> ActRequest:
    return ActRequest(kind, TargetSelector((SPEAKER,)), IdempotencyKey(key), dry_run=dry_run)


def _mute_of_the_lounge_speaker(rig: Rig) -> None:
    """Script policy's approval of a mute of the lounge speaker, at 25 % in the mirror."""
    rig.shows(make_state(SPEAKER, "idle", volume_level=0.25))
    rig.approves(SPEAKER, service=SET, data={"volume_level": 0.0})


async def test_what_a_mute_kept_is_carried_to_policy_by_the_next_proposal() -> None:
    rig = Rig()
    _mute_of_the_lounge_speaker(rig)

    muted = final(await rig.control.act(ctx(), _request(_K.MUTE), FIRST))
    rig.approves(SPEAKER, service=SET, data={"volume_level": 0.25})
    unmuted = final(await rig.control.act(ctx(), _request(_K.UNMUTE, "turn-2-call-1"), FIRST))

    assert muted.status is unmuted.status is EnvelopeStatus.OK
    first, second = rig.policy.evaluations
    assert first.proposal.volumes_before_mute == {}
    assert second.proposal.volumes_before_mute == {SPEAKER: 25.0}
    assert rig.deps.muted.remembered() == {}  # the unmute set it back


async def test_a_replayed_run_and_a_dry_run_keep_nothing() -> None:
    rig = Rig()
    _mute_of_the_lounge_speaker(rig)
    rig.runner.replaying = True
    await rig.control.act(ctx(), _request(_K.MUTE), FIRST)
    rig.approves(SPEAKER, service=SET, data={"volume_level": 0.0})

    await rig.control.act(ctx(), _request(_K.MUTE, "turn-2-call-1", dry_run=True), FIRST)

    assert rig.deps.muted.remembered() == {}


async def test_a_mute_whose_caller_hung_up_while_it_ran_is_kept_as_sent() -> None:
    # The run goes on without its caller. Unlike `undo`, which is about the caller's LAST
    # action, what an `unmute` sets back belongs to the player: it is kept.
    rig = Rig()
    _mute_of_the_lounge_speaker(rig)
    rig.runner.gate = asyncio.Event()

    call = asyncio.ensure_future(rig.control.act(ctx(), _request(_K.MUTE), FIRST))
    await rig.clock.settle()
    call.cancel()
    await asyncio.gather(call, return_exceptions=True)

    assert call.cancelled()
    assert len(rig.runner.executed) == 1
    assert rig.deps.muted.remembered() == {SPEAKER: 25.0}
