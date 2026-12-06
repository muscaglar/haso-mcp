"""The voice mount's reads in the composition, and the words their values are said in.

`find`, `query` and the context documents are one `ReadService`. policy.yaml's `spoken` key says
in which language a reading, a moment or a duration is put into words beside its value, and in
which time zone a time or a day is said: its own `timezone`, else the `weather` key's, else none
(then no time or date is worded at all). `wire_spoken` is the one place that decides it; the
weather read and the household's agenda take what it returns.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from haso_house import usecases
from haso_house.domain import PolicyDocument, SpokenForms
from haso_house.ports import (
    CallGuard,
    Clock,
    HouseView,
    PolicyDecider,
    RecorderReader,
    TargetLookup,
    Telemetry,
)
from haso_mcp.config import Settings, read_owner_text


def wire_spoken(policy: PolicyDocument) -> SpokenForms:
    """The spoken forms policy.yaml asks for, in the house's time zone when one is written."""
    weather = policy.weather
    named = policy.spoken.timezone or (None if weather is None else weather.timezone)
    return SpokenForms.of(policy.spoken, None if named is None else ZoneInfo(named))


def wire_reads(
    guard: CallGuard,
    house: HouseView,
    lookup: TargetLookup,
    decider: PolicyDecider,
    recorder: RecorderReader,
    clock: Clock,
    telemetry: Telemetry,
    settings: Settings,
    vocabulary: usecases.Vocabulary,
    spoken: SpokenForms,
) -> usecases.ReadService:
    """Return the read use case with the owner's two texts, read once here at start-up.

    Raises:
        ConfigError: An owner text is named and cannot be read.
    """
    return usecases.ReadService(
        guard, house, lookup, decider, recorder, clock, telemetry,
        persona=read_owner_text("persona_file", settings.persona_file),
        quirks=read_owner_text("quirks_file", settings.quirks_file),
        vocabulary=vocabulary,
        spoken=spoken,
    )  # fmt: skip
