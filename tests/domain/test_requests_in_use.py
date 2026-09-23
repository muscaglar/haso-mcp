"""What the request values are FOR, seen from a node, behind the real server.

The tables of `test_actions.py` and `test_turn_claims.py` say what a digest binds and how a claim
is read. These flows show what breaks in a house when one of them is wrong: a second request
answered from the first one's stored report, a reassuring claim read where a suspicious one was
sent, a secret that reaches the audit trail.
"""

from __future__ import annotations

from haso_house.domain import AuditKind, EntityId, Recognition, RecognitionSource, key_hash
from haso_house.testing import KITCHEN_NODE_KEY, Elm, FakeHouse, make_entity
from tests.e2e.harness import act, open_cottage, turn

ON = "turn on the kitchen lights"
OFF = "turn off the kitchen lights"
RADIO = EntityId("media_player.kitchen_radio")


# ------------------------------------------------------------------------------------------------
# One idempotency key, two different requests: the replay window must not answer the second
# from the first. The entity is the same in both, so the digest alone can tell them apart.
# ------------------------------------------------------------------------------------------------


def _teach_both_sentences(house: FakeHouse) -> None:
    for text, intent in ((ON, "HassTurnOn"), (OFF, "HassTurnOff")):
        heard = Recognition(RecognitionSource.BUILTIN, intent, candidates=(Elm.kitchen_ceiling,))
        house.script_sentence(text, heard)


async def test_a_sentence_corrected_under_the_same_key_is_not_answered_from_the_first_one() -> None:
    # A node that keys per turn and sends the sentence again after speech-to-text corrected it.
    async with open_cottage(_teach_both_sentences) as cottage:
        heard = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", {"text": ON, "idempotency_key": "turn-9"}
        )
        corrected = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", {"text": OFF, "idempotency_key": "turn-9"}
        )

        assert heard.outcome == ("ok", None)
        assert corrected.outcome == ("refused", "idempotency_conflict")
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
        calls = cottage.records(AuditKind.TOOL_CALL)
        assert [(call.status, call.reason) for call in calls] == [
            ("ok", None),
            ("refused", "idempotency_conflict"),
        ]


# ------------------------------------------------------------------------------------------------
# A claim can only raise suspicion, so the suspicious claims are the ones that must be read.
# ------------------------------------------------------------------------------------------------


async def test_a_session_that_says_it_is_tainted_can_still_look_but_no_longer_touch() -> None:
    async with open_cottage() as cottage:
        tainted = turn("kitchen-s3", tainted=True, sources=["web"])

        acted = await cottage.call(
            KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling]), claims=tainted
        )
        found = await cottage.call(
            KITCHEN_NODE_KEY, "find", {"query": "kitchen ceiling"}, claims=tainted
        )

        assert acted.outcome == ("refused", "tainted_session")
        assert acted.envelope["say"] == "Ask me again after the wake word and I'll do it."
        assert cottage.state_of(Elm.kitchen_ceiling) == "off"
        assert cottage.link.service_calls == ()
        assert found.outcome == ("ok", None)
        assert found.detail["entities"][0]["entity_id"] == Elm.kitchen_ceiling


# ------------------------------------------------------------------------------------------------
# The audit record "never holds keys, tokens, key hashes or state attributes": checked on the
# VALUES that reach the trail, since a field called `text` or `reason` can hold anything.
# ------------------------------------------------------------------------------------------------

_STOLEN = "elm-a-key-somebody-guessed"
_ATTRIBUTE_SECRET = "tok-elm-radio-cloud-session"
_NOW_PLAYING = "Elm Cottage Breakfast Show"


def _add_a_radio_with_a_token_in_its_attributes(house: FakeHouse) -> None:
    radio = make_entity(str(RADIO), area="kitchen", supported_features=1 | 4 | 16384)
    house.add_entity(
        radio, "playing", volume_level=0.3, access_token=_ATTRIBUTE_SECRET, media_title=_NOW_PLAYING
    )


async def test_no_line_of_the_trail_holds_a_key_its_hash_or_a_state_attribute() -> None:
    async with open_cottage(_add_a_radio_with_a_token_in_its_attributes) as cottage:
        refused = await cottage.call(_STOLEN, "act", act("media_pause", ids=[RADIO]))
        paused = await cottage.call(KITCHEN_NODE_KEY, "act", act("media_pause", ids=[RADIO]))
        asked = await cottage.call(
            KITCHEN_NODE_KEY, "query", {"kind": "state", "entity_ids": [str(RADIO)]}
        )

        assert refused.http_status == 401
        assert (paused.outcome, asked.outcome) == (("ok", None), ("ok", None))
        lines = [str(record.to_wire()) for record in cottage.audit.records]
        kinds = {record.kind for record in cottage.audit.records}
        assert {
            AuditKind.AUTH,
            AuditKind.DECISION,
            AuditKind.EXECUTION,
            AuditKind.TOOL_CALL,
        } <= kinds
        secrets = (
            _STOLEN,
            key_hash(_STOLEN),
            KITCHEN_NODE_KEY,
            key_hash(KITCHEN_NODE_KEY),
            _ATTRIBUTE_SECRET,
            _NOW_PLAYING,
        )
        assert not [(secret, line) for line in lines for secret in secrets if secret in line]
