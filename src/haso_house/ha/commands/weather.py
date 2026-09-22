"""The reply of `weather.get_forecasts`, which is a provider's data: read defensively.

UNVERIFIED against a real Home Assistant. Assumed shape of the result of the service call:
`{"response": {<entity id>: {"forecast": [row, ...]}}}`. The envelope must be exactly that, or
the reply is loud (`HaDecodeError`): "no forecast" is an answer a person acts on. The ROWS are
never trusted and never loud: `typed_forecast` of the domain keeps typed fields and drops the rest.
"""

from __future__ import annotations

from collections.abc import Sequence

from haso_house.domain import ForecastEntry, GetWeatherForecast, JsonValue, typed_forecast
from haso_house.ha.commands.json_fields import as_list, as_object


def forecast_from(
    request: GetWeatherForecast, results: Sequence[JsonValue]
) -> tuple[ForecastEntry, ...]:
    """Return the asked entity's forecast as typed entries, earliest first, cut to its cap."""
    reply = as_object(results[0], "the weather reply")
    answers = as_object(reply.get("response"), "the weather response")
    answer = as_object(answers.get(request.entity_id), "the weather entity's answer")
    rows = as_list(answer.get("forecast"), "the forecast")
    return typed_forecast(rows, request.forecast)
