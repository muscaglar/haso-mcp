"""Raw tool arguments into domain requests, validated by this server and nobody else.

The SDK's low-level server hands a handler whatever JSON the client sent. Each parser enforces the
tool's published schema (`haso_mcp.schemas`, docs/CONTRACTS.md section 3): required fields, exact
JSON types, ranges, closed objects. Then it builds the frozen domain request, whose own invariants
apply on top. The caller's identity and area never come from arguments: they come from its key.

Every refusal is an `InvalidValueError`, which the servers answer `refused / invalid_arguments`.
Its text is made of THIS project's words only: the path of a field and the rule it broke. It never
repeats a value or an unknown key: the client wrote both, and the text may travel back or be logged.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import cast

from haso_house.domain import actions, diagnostics, ids, node, outbox, readings, resolution, tiers
from haso_house.domain.errors import InvalidValueError

MAX_ACK_ANSWER_LENGTH = 300
"""Longest `answer` an `outbox_ack` may carry."""

MAX_CONTRACT_NUMBER = 1_000_000
"""Largest contract number a manifest may name: both ends of its range are logged as sent."""

_ROOT = "arguments"
_DEFAULT_LANGUAGE = "en-GB"
_DEFAULT_ROWS = 50
_ACTION_KEYS = ("action", "targets", "value", "unit")
_TARGET_KEYS = ("entity_ids", "area", "domain", "name")


class _Fields:
    """One JSON object of arguments, read field by field against its schema.

    Construction refuses anything that is not an object, and any key the schema does not list.
    Each reader refuses a missing required field, a wrong JSON type and a value out of range.
    """

    def __init__(self, raw: object, path: str, *allowed: str) -> None:
        if not isinstance(raw, Mapping):
            raise InvalidValueError(f"{path} must be an object")
        self._raw = cast("Mapping[object, object]", raw)
        self.path = path
        if any(key not in allowed for key in self._raw):
            raise InvalidValueError(f"{path} accepts only: {', '.join(allowed)}")

    def has(self, key: str) -> bool:
        """Whether the client sent this field at all."""
        return key in self._raw

    def text(self, key: str, *, least: int = 0, most: int | None = None) -> str:
        """Read a required string whose length is inside `least..most`."""
        value = self._required(key)
        if not isinstance(value, str):
            raise self._broken(key, "must be a string")
        if len(value) < least or (most is not None and len(value) > most):
            raise self._broken(key, f"must be {_span(least, most)} characters long")
        return value

    def optional_text(self, key: str, *, most: int | None = None) -> str | None:
        """Read a string that may be absent. An explicit null is a wrong type, not an absence."""
        return self.text(key, most=most) if self.has(key) else None

    def sentence(self, key: str) -> str:
        """Read what a person said: 1 to 500 characters, not blank. One rule for every tool."""
        value = self.text(key, least=1, most=actions.MAX_UTTERANCE_LENGTH)
        if not value.strip():
            raise self._broken(key, "must not be blank")
        return value

    def integer(
        self, key: str, least: int, most: int | None = None, default: int | None = None
    ) -> int:
        """Read an integer inside `least..most`; without a `default` the field is required."""
        if default is not None and not self.has(key):
            return default
        value = self._required(key)
        if isinstance(value, float) and value.is_integer():
            value = int(value)  # `8.0` is an integer to the published JSON Schema, so here too
        if isinstance(value, bool) or not isinstance(value, int):
            raise self._broken(key, "must be an integer")
        if value < least or (most is not None and value > most):
            raise self._broken(key, f"must be {_span(least, most)}")
        return value

    def choice[E: StrEnum](self, key: str, kind: type[E]) -> E:
        """Read a required member of a closed vocabulary, by its wire value."""
        value = self._required(key)
        for member in kind:
            if isinstance(value, str) and value == member.value:
                return member
        raise self._broken(key, f"must be one of: {', '.join(kind)}")

    def amount_or_word(self, key: str) -> float | str | None:
        """Read an optional string or FINITE number: NaN compares false with every clamp bound."""
        if not self.has(key):
            return None
        value = self._raw[key]
        if isinstance(value, str):
            return value
        if isinstance(value, int | float) and not isinstance(value, bool):
            with contextlib.suppress(OverflowError):  # an integer too large for any float
                if math.isfinite(value):
                    return value
        raise self._broken(key, "must be a finite number or a string")

    def entity_ids(self, key: str, most: int, *, least: int = 0) -> tuple[ids.EntityId, ...]:
        """Read an array of `least..most` entity ids; with `least=0` it may be absent."""
        if least == 0 and not self.has(key):
            return ()
        value = self._required(key)
        if not isinstance(value, list | tuple):
            raise self._broken(key, "must be an array of entity ids")
        items = cast("Sequence[object]", value)
        if not least <= len(items) <= most:
            raise self._broken(key, f"must hold {_span(least, most)} entity ids")
        return tuple(_entity_id(item, f"{self.path}.{key}[]") for item in items)

    def entity_id(self, key: str) -> ids.EntityId:
        """Read one required entity id."""
        return _entity_id(self._required(key), f"{self.path}.{key}")

    def child(self, key: str, *allowed: str) -> _Fields:
        """Read a required nested object that accepts only the `allowed` keys."""
        return _Fields(self._required(key), f"{self.path}.{key}", *allowed)

    def _required(self, key: str) -> object:
        if key not in self._raw:
            raise self._broken(key, "is required")
        return self._raw[key]

    def _broken(self, key: str, rule: str) -> InvalidValueError:
        return InvalidValueError(f"{self.path}.{key} {rule}")


def _span(least: int, most: int | None) -> str:
    return f"at least {least}" if most is None else f"{least} to {most}"


def _entity_id(value: object, path: str) -> ids.EntityId:
    # The domain's own refusal quotes the text it was given, so it is dropped, not re-raised:
    # the error below is raised outside the handler and carries no trace of the value.
    if isinstance(value, str):
        with contextlib.suppress(InvalidValueError):
            return ids.parse_entity_id(value)
    raise InvalidValueError(f"{path} must be an entity id such as light.kitchen_ceiling")


def _idempotency_key(fields: _Fields) -> ids.IdempotencyKey:
    key = fields.text("idempotency_key", least=1, most=actions.MAX_IDEMPOTENCY_KEY_LENGTH)
    return ids.IdempotencyKey(key)


def _language(fields: _Fields) -> str:
    return fields.optional_text("language") or _DEFAULT_LANGUAGE


def _selector(fields: _Fields, most: int) -> actions.TargetSelector:
    return actions.TargetSelector(
        entity_ids=fields.entity_ids("entity_ids", most),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        name=fields.optional_text("name"),
    )


def _action(fields: _Fields) -> diagnostics.ExplainedAction:
    """Read `action`, `targets`, `value` and `unit`, which `act` and `policy_explain` share."""
    targets = _selector(fields.child("targets", *_TARGET_KEYS), tiers.WITNESS_MAX_ENTITIES)
    if targets.is_empty:
        raise InvalidValueError(f"{fields.path}.targets must name at least one target")
    return diagnostics.ExplainedAction(
        kind=fields.choice("action", actions.ActionKind),
        targets=targets,
        value=fields.amount_or_word("value"),
        unit=fields.optional_text("unit"),
    )


def parse_handle_utterance(arguments: Mapping[str, object]) -> actions.UtteranceRequest:
    """Parse the arguments of `handle_utterance`."""
    fields = _Fields(arguments, _ROOT, "text", "language", "idempotency_key")
    text = fields.sentence("text")
    return actions.UtteranceRequest(text, _idempotency_key(fields), _language(fields))


def parse_act(arguments: Mapping[str, object]) -> actions.ActRequest:
    """Parse the arguments of `act`. A selector that names nothing at all is refused here."""
    fields = _Fields(arguments, _ROOT, *_ACTION_KEYS, "idempotency_key")
    action = _action(fields)
    key = _idempotency_key(fields)
    return actions.ActRequest(action.kind, action.targets, key, action.value, action.unit)


def parse_run_routine(arguments: Mapping[str, object]) -> actions.RoutineRequest:
    """Parse the arguments of `run_routine`. Whether the routine exists is policy's question."""
    fields = _Fields(arguments, _ROOT, "routine", "idempotency_key")
    return actions.RoutineRequest(ids.RoutineId(fields.text("routine")), _idempotency_key(fields))


def parse_find(arguments: Mapping[str, object]) -> resolution.FindRequest:
    """Parse the arguments of `find`."""
    fields = _Fields(arguments, _ROOT, "query", "area", "domain", "limit")
    return resolution.FindRequest(
        query=fields.optional_text("query"),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, resolution.MAX_FIND_LIMIT, resolution.MAX_FIND_LIMIT),
    )


def parse_query(arguments: Mapping[str, object]) -> readings.ReadQuery:
    """Parse the arguments of `query`. No target at all means the caller's own room."""
    keys = ("kind", "entity_ids", "area", "domain", "state", "period_hours")
    fields = _Fields(arguments, _ROOT, *keys)
    return readings.ReadQuery(
        kind=fields.choice("kind", readings.QueryKind),
        targets=_selector(fields, readings.MAX_QUERY_ENTITIES),
        state=fields.optional_text("state"),
        period_hours=fields.integer(
            "period_hours", 1, readings.MAX_PERIOD_HOURS, readings.DEFAULT_PERIOD_HOURS
        ),
    )


def parse_node_hello(arguments: Mapping[str, object]) -> node.NodeManifest:
    """Parse the arguments of `node_hello` into the node's manifest."""
    keys = ("name", "version", "contract_min", "contract_max")
    manifest = _Fields(arguments, _ROOT, "manifest").child("manifest", *keys)
    return node.NodeManifest(
        name=manifest.text("name", most=node.MAX_NODE_NAME_LENGTH),
        version=manifest.text("version", most=node.MAX_NODE_NAME_LENGTH),
        contract_min=manifest.integer("contract_min", 1, MAX_CONTRACT_NUMBER),
        contract_max=manifest.integer("contract_max", 1, MAX_CONTRACT_NUMBER),
    )


def parse_outbox_ack(arguments: Mapping[str, object]) -> outbox.OutboxAck:
    """Parse the arguments of `outbox_ack`.

    `answer` is checked, then DROPPED here at the edge: a person said it, v0.1 has no use for
    it, and what is never passed on cannot reach a log or the audit trail.
    """
    fields = _Fields(arguments, _ROOT, "id", "result", "answer")
    fields.optional_text("answer", most=MAX_ACK_ANSWER_LENGTH)
    result = fields.choice("result", outbox.AckResult)
    return outbox.OutboxAck(ids.OutboxItemId(fields.text("id")), result)


def parse_registry_list(arguments: Mapping[str, object]) -> diagnostics.ListingRequest:
    """Parse the arguments of `registry_list`."""
    fields = _Fields(arguments, _ROOT, "kind", "area", "domain", "limit")
    return diagnostics.ListingRequest(
        kind=fields.choice("kind", diagnostics.ListingKind),
        area=fields.optional_text("area"),
        domain=fields.optional_text("domain"),
        limit=fields.integer("limit", 1, diagnostics.MAX_LISTING_LIMIT, _DEFAULT_ROWS),
    )


def parse_entity_get(arguments: Mapping[str, object]) -> ids.EntityId:
    """Parse the arguments of `entity_get`: one entity id."""
    return _Fields(arguments, _ROOT, "entity_id").entity_id("entity_id")


def parse_history(arguments: Mapping[str, object]) -> diagnostics.HistoryRequest:
    """Parse the arguments of `history` and `logbook`. The request type refuses occupancy ids."""
    fields = _Fields(arguments, _ROOT, "entity_ids", "period_hours")
    return diagnostics.HistoryRequest(
        entity_ids=fields.entity_ids("entity_ids", diagnostics.MAX_HISTORY_ENTITIES, least=1),
        period_hours=fields.integer(
            "period_hours", 1, diagnostics.MAX_HISTORY_HOURS, readings.DEFAULT_PERIOD_HOURS
        ),
    )


def parse_tail(arguments: Mapping[str, object]) -> diagnostics.TailRequest:
    """Parse the arguments of `system_log` and of `audit_tail`: how many rows."""
    fields = _Fields(arguments, _ROOT, "limit")
    return diagnostics.TailRequest(
        fields.integer("limit", 1, diagnostics.MAX_TAIL_LIMIT, _DEFAULT_ROWS)
    )


def parse_policy_explain(arguments: Mapping[str, object]) -> diagnostics.ExplainRequest:
    """Parse the arguments of `policy_explain`: a client, and one utterance or one action."""
    fields = _Fields(arguments, _ROOT, "client", "utterance", "language", "action")
    action = _action(fields.child("action", *_ACTION_KEYS)) if fields.has("action") else None
    return diagnostics.ExplainRequest(
        client_id=ids.ClientId(fields.text("client")),
        utterance=fields.sentence("utterance") if fields.has("utterance") else None,
        action=action,
        language=_language(fields),
    )
