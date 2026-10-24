"""`location`: where the house is, from Home Assistant's own configuration, rounded on the way out.

One bounded read through `LocationReader` per call; nothing is cached, so a location the owner
moves in Home Assistant is the next answer. The coordinates leave rounded to policy.yaml's
`decimals`, beside the owner's own `place`. It is the owner's data, not a third party's, so the
read taints no session, and no coordinate reaches the audit trail or a log line.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import CallContext, EntryPoint, LocationConfig, ReasonCode, ToolEnvelope
from haso_house.ports import CallGuard, Clock, HouseError, LocationReader


class LocationService:
    """Implements `LocationUseCase`. Built only when policy.yaml has a `location` key."""

    def __init__(
        self, guard: CallGuard, reader: LocationReader, config: LocationConfig, clock: Clock
    ) -> None:
        self._guard = guard
        self._reader = reader
        self._config = config
        self._clock = clock

    async def location(self, ctx: CallContext) -> ToolEnvelope:
        """Answer where the house is: typed fields only, the coordinates rounded. Never raises."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.LOCATION)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._read()
        # The trail says THAT the location was asked for, and nothing of what was answered.
        return await self._guard.conclude(ctx, envelope, started)

    async def _read(self) -> ToolEnvelope:
        try:
            location = await self._reader.location()
        except HouseError:  # down, late, refused, or a configuration that holds no location
            return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
        return ToolEnvelope.ok(detail=location.to_wire(self._config))
