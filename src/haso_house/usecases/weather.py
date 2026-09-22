"""`weather`: the ONE weather entity policy.yaml names, read and reduced to typed fields.

The current weather is the mirror's state; a forecast is one bounded read through `WeatherReader`,
which a caller cannot aim. What a provider sent is untrusted, and the domain types it becomes
(`WeatherNow`, `WeatherUnits`, `ForecastEntry`) have no field a text could travel in. Nothing is
cached, and no weather data reaches the audit trail or a log line.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from types import MappingProxyType
from zoneinfo import ZoneInfo

from haso_house.domain import (
    CallContext,
    EntryPoint,
    ForecastEntry,
    ForecastKind,
    JsonValue,
    ReasonCode,
    ToolEnvelope,
    WeatherConfig,
    WeatherNow,
    WeatherRequest,
    WeatherUnits,
    WeatherWhen,
)
from haso_house.ports import (
    CallGuard,
    Clock,
    HouseError,
    HouseNotSyncedError,
    HouseView,
    WeatherReader,
)

_FORECAST: Mapping[WeatherWhen, ForecastKind] = MappingProxyType(
    {
        WeatherWhen.TODAY: ForecastKind.HOURLY,
        WeatherWhen.TOMORROW: ForecastKind.DAILY,
        WeatherWhen.WEEK: ForecastKind.DAILY,
    }
)
"""Which forecast a period is read from. `now` is not here: it asks Home Assistant nothing."""

_WEEK_DAYS = 7
_AN_HOUR = timedelta(hours=1)


class WeatherService:
    """Implements `WeatherUseCase`. Built only when policy.yaml has a `weather` key."""

    def __init__(
        self,
        guard: CallGuard,
        house: HouseView,
        reader: WeatherReader,
        config: WeatherConfig,
        clock: Clock,
    ) -> None:
        """`config.timezone` was checked when the policy was loaded: its days are the answer's."""
        self._guard = guard
        self._house = house
        self._reader = reader
        self._entity = config.entity
        self._zone = ZoneInfo(config.timezone)
        self._clock = clock

    async def weather(self, ctx: CallContext, request: WeatherRequest) -> ToolEnvelope:
        """Answer the current weather and the asked period's forecast. Never raises."""
        # The tool is fixed HERE: admission and audit must not trust what an adapter wrote.
        ctx = replace(ctx, tool=EntryPoint.WEATHER)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = await self._read(request.when)
        # The trail says WHICH period was asked for, and nothing of what was answered.
        return await self._guard.conclude(ctx, envelope, started, text=request.when.value)

    async def _read(self, when: WeatherWhen) -> ToolEnvelope:
        try:
            snapshot = self._house.snapshot()
        except HouseNotSyncedError:
            return ToolEnvelope.because(ReasonCode.HOUSE_NOT_SYNCED)
        entity = snapshot.by_ref(self._entity)  # None for no entity, and for more than one
        state = None if entity is None else snapshot.state(entity.entity_id)
        if state is None or not state.is_available:
            return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
        detail: dict[str, JsonValue] = {
            "when": when.value,
            "now": WeatherNow.of(state).to_wire(),
            "units": WeatherUnits.of(state).to_wire(),
        }
        kind = _FORECAST.get(when)
        if kind is not None:
            try:
                entries = await self._reader.forecast(kind)
            except HouseError:  # refused, late, the link down, or a reply that is no forecast
                return ToolEnvelope.because(ReasonCode.HISTORY_UNAVAILABLE)
            detail["forecast"] = [entry.to_wire(kind) for entry in self._within(when, entries)]
        return ToolEnvelope.ok(detail=detail)

    def _within(self, when: WeatherWhen, entries: Sequence[ForecastEntry]) -> list[ForecastEntry]:
        """The entries of the asked period, in whole days of the policy's time zone."""
        now = self._clock.now()
        today = now.astimezone(self._zone).date()
        dated = [(entry.at.astimezone(self._zone).date(), entry) for entry in entries]
        if when is WeatherWhen.TODAY:  # what is left of it, the running hour included
            return [entry for day, entry in dated if day == today and entry.at > now - _AN_HOUR]
        if when is WeatherWhen.TOMORROW:
            return [entry for day, entry in dated if day == today + timedelta(days=1)][:1]
        return [entry for day, entry in dated if 0 <= (day - today).days < _WEEK_DAYS]
