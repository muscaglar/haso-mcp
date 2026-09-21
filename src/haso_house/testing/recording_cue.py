"""A recording `OutboxCue`, for asserting that a queued announcement cued the right outbox."""

from __future__ import annotations


class RecordingOutboxCue:
    """Remembers every cue instead of notifying anyone.

    Attributes:
        cues: The outbox URIs that were cued, in order.
    """

    def __init__(self) -> None:
        self.cues: list[str] = []

    async def cue(self, outbox_uri: str) -> None:
        """Remember that `outbox_uri` was cued."""
        self.cues.append(outbox_uri)
