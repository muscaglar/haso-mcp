"""Recognise a sentence WITHOUT executing it: the fast path's one question to Home Assistant.

The recogniser asks what a sentence WOULD do and hands back Home Assistant's reading of it. The
targets in that reading are CANDIDATES (see `Recognition`); narrowing them is the intent table's
job, and deciding whether the caller may act on them is the policy engine's.

It can only ask through the `SentenceRecogniser` port, which has no way to make Home Assistant
process or handle a sentence: that would run with the server's credential and no policy.

The text is meant to be what speech-to-text heard. A client's harness must never feed the output
of a language model into this path; nothing in this module can check that, so it is not relied on
for anything: the plan still meets the full policy engine.
"""

from __future__ import annotations

from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.ports.ha_roles import SentenceRecogniser
from haso_house.ports.telemetry import Telemetry

MAX_FAST_PATH_WORDS = 12
"""A longer sentence is not a plain command. It skips recognition and goes to the client's model."""


class Recogniser:
    """Asks Home Assistant what a sentence would do. Executes nothing, and keeps no state.

    The catalogue of v0.1 has no event that belongs to recognition alone: the fast path's log
    line, span and counter describe a whole plan, and the planner writes them. The telemetry port
    is part of the constructor so that the composition root wires every fast-path class alike.
    """

    def __init__(self, recogniser: SentenceRecogniser, telemetry: Telemetry) -> None:
        self._recogniser = recogniser
        self._telemetry = telemetry

    async def recognise(self, text: str, language: str, device_id: str | None) -> Recognition:
        """Return Home Assistant's reading of `text`, or "nothing matched" for a long sentence.

        A sentence of more than `MAX_FAST_PATH_WORDS` words is answered without asking. The wait
        is bounded by the port: its implementation gives every request a time limit.

        Args:
            text: What speech-to-text heard. Never logged, here or anywhere below.
            language: BCP 47 tag, such as `en-GB`.
            device_id: The device of the caller's anchor entity, which gives a sentence that
                names no area its area; None when the caller has no usable anchor.

        Raises:
            InvalidValueError: Empty or over-long text.
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply in time.
        """
        if len(text.split()) > MAX_FAST_PATH_WORDS:
            return Recognition(RecognitionSource.NONE)
        return await self._recogniser.recognise(text, language, device_id)
