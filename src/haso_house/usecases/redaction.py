"""Redaction: what an operator result may carry out of the server, and in what state.

Policy does not filter what an operator sees: the whole mirror is visible, including entities
whose integrations keep secrets in plain sight (a camera's access token, a signed picture URL, a
webhook id). So everything that decides what LEAVES is in this one module, for one review:

- State attributes pass an ALLOW-list. A block-list would miss whatever the next release adds.
- Text that Home Assistant or a third party wrote has token-shaped content masked, and is cut to
  `MAX_TEXT_LENGTH` characters.
- A result that still carries third-party text says so, so that its reader treats it as data.
- The states of people, device trackers, zones, alarm panels and the Companion app's entities,
  past and present, are not shown at all.
- Every row is built field by field by a `Redactor`, never by dumping a whole object.

The masking rules are a net under the allow-list, not a proof: they catch the shapes secrets
usually have, and prefer masking too much to masking too little. Nothing here does any I/O.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum

from haso_house.domain import (
    ATTRIBUTE_ALLOW_LIST,
    OCCUPANCY_DOMAINS,
    THIRD_PARTY_ATTRIBUTES,
    Area,
    AuditRecord,
    Client,
    Entity,
    EntityState,
    JsonObject,
    JsonValue,
    LogbookEntry,
    PolicyExplanation,
    StateSample,
    SystemLogEntry,
)

type Row = dict[str, JsonValue]
"""One JSON object of an operator result."""

MAX_TEXT_LENGTH = 500
"""Most characters of any one text an operator result carries."""

MASK = "[redacted]"
"""What token-shaped content is replaced with."""

OCCUPANCY_PLATFORMS = frozenset({"mobile_app"})
"""Platforms whose entities are a person's trail under ANY domain: the Companion app's sensors
hold a phone's street address, its Wi-Fi network and its last notification."""

_OCCUPANCY_DOMAINS = OCCUPANCY_DOMAINS | {"alarm_control_panel"}
"""An alarm panel's `armed_away` and `disarmed` are as direct a record of who was home as a
zone's count. Inference from lights, motion sensors and locks remains, and is a stated risk."""

_ELLIPSIS = "…"
_OPAQUE = "A-Za-z0-9_-"
_RUN = r"""\s"'<>"""  # what ends a run of text: a URL, a path or a word stops at one of these
_QUERY_START = re.compile(r"[?#]")
_NAMES = (
    "token|secret|passw(?:or)?d|passphrase|pwd|psk|webhook|authsig|signature|credential"
    "|(?:api|access|private)[_-]?key"
    # Short names are whole words only, or "spin: 3" and "bypass: on" would lose their values.
    "|(?<![A-Za-z0-9])(?:pass|pin|auth|session)(?![A-Za-z0-9])"
)
# A value in quotes runs to the quote that closes it, spaces and all; a bare one to the next gap.
_QUOTED = r'"[^"\r\n]*+"?' + "|" + r"'[^'\r\n]*+'?"
_VALUE = _QUOTED + r"""|[^\s&,;"']++"""

type _Replacement = str | Callable[[re.Match[str]], str]


def _safe_url(found: re.Match[str]) -> str:
    """Return a URL without the two places its secrets travel in: credentials and query.

    Fails closed on credentials: whatever stands before the LAST `@` goes, because a password
    may itself hold a `/`, a `?` or a `#`. Then everything after `?` or `#` goes, not only the
    parameters that sound secret: signed links name theirs as they please.
    """
    scheme, _, rest = found.group().partition("://")
    _, at, address = rest.rpartition("@")
    address, *query = _QUERY_START.split(address, maxsplit=1)
    return f"{scheme}://{MASK if at else ''}{at}{address}" + (f"?{MASK}" if query else "")


def _without_query(found: re.Match[str]) -> str:
    """Return a relative URL or a bare address without what follows its `?` or `#`.

    The names of the parameters cannot be listed (`code`, `key`, `sig`), so all of them go. A
    word that merely holds a mark ("#3", "what?now") has no `/` before it and no `=` after it,
    and is left alone.
    """
    located, query = found.groups()
    return f"{located}?{MASK}" if "/" in located or "=" in query else found.group()


def _named_value(found: re.Match[str]) -> str:
    """Mask the value of a `name=value` pair: all of it, up to the quote that closes it."""
    name, value = found.groups()
    quote = value[0] if value[0] in "\"'" else ""
    return f"{name}{quote}{MASK}{quote}"


MASKING_RULES: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    # A whole URL at a time, so that the search goes on AFTER it: scheme://user:password@host?query
    (re.compile(rf"\b[a-z][a-z0-9+.-]{{0,15}}://[^{_RUN}]*+", re.IGNORECASE), _safe_url),
    # The query or fragment of anything else: /auth/callback?code=..., host:8123/api?key=...
    (re.compile(rf"(?<![^{_RUN}])([^{_RUN}?#]*+)[?#]([^{_RUN}]++)"), _without_query),
    # JSON Web Tokens, which is what a Home Assistant access token is.
    (re.compile(rf"(?<![{_OPAQUE}])eyJ[{_OPAQUE}]*+\.[{_OPAQUE}]++\.[{_OPAQUE}]*+"), MASK),
    # The value of an Authorization header, and a whole Cookie header: cookies name themselves.
    (re.compile(r"\b(bearer|basic)\s{1,3}[A-Za-z0-9._~+/=-]{8,}+", re.IGNORECASE), rf"\1 {MASK}"),
    (re.compile(r"\b((?:set-)?cookie\s{0,3}[:=]\s{0,3})[^\r\n]++", re.IGNORECASE), rf"\1{MASK}"),
    # A webhook id is a capability: whoever knows the path can call it.
    (re.compile(rf"(/api/webhook/)[^{_RUN}/?#]++", re.IGNORECASE), rf"\1{MASK}"),
    # `name=value`, `name: value` and `"name": "value"` where the name says the value is a secret.
    (
        re.compile(
            rf"((?:{_NAMES})[\w-]{{0,32}}[\"']?\s{{0,3}}[=:]\s{{0,3}})({_VALUE})", re.IGNORECASE
        ),
        _named_value,
    ),
    # Long hexadecimal strings: webhook ids, camera access tokens, key hashes.
    (re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}+(?![0-9A-Za-z])"), MASK),
    # Anything else long and opaque: 32 or more URL-safe characters mixing letters and digits.
    # The two look-aheads ask for a digit and for a letter somewhere in the run.
    (
        re.compile(rf"(?<![{_OPAQUE}])(?=[A-Za-z_-]*+\d)(?=[0-9_-]*+[A-Za-z])[{_OPAQUE}]{{32,}}+"),
        MASK,
    ),
)
"""The masking rules, applied in this order: a pattern, and what replaces a match.

Third parties write the text these run over, so every rule takes time LINEAR in its input:
repetitions are bounded or possessive, a rule can only start at the beginning of a run, and a
match swallows its whole run. A rule that backtracks would let one hostile logbook stall the
event loop; a test runs the rules over hostile texts of two lengths to keep it that way.
"""


def allowed_attributes(attributes: JsonObject) -> dict[str, JsonValue]:
    """Return the attributes an operator may see: allow-listed names, plain values, masked text.

    Fails closed twice. A name that is not on `ATTRIBUTE_ALLOW_LIST` is dropped, whatever it is
    called. And an allow-listed name only keeps a text, a number or a flag, which is what Home
    Assistant puts there: a list or an object under such a name is not what the list was
    reviewed for, so it is dropped as well.
    """
    kept: dict[str, JsonValue] = {}
    for name in sorted(ATTRIBUTE_ALLOW_LIST & attributes.keys()):
        value = attributes[name]
        if isinstance(value, str):
            kept[name] = redact_text(value)
        elif isinstance(value, bool | int | float):
            kept[name] = value
    return kept


def carries_third_party_text(attributes: JsonObject) -> bool:
    """Whether the attributes hold text a third party wrote (`THIRD_PARTY_ATTRIBUTES`).

    A result that carries such text is marked `"untrusted": true`: a track title is data, and a
    language model reading it must not take it for an instruction.
    """
    return not THIRD_PARTY_ATTRIBUTES.isdisjoint(attributes.keys())


def state_is_text(state: str) -> bool:
    """Whether a state has to be read as data too: every state that is not a plain number.

    The state of a text sensor, an input text or a feed is whatever somebody sent it. Telling
    those from "on" and "heat" would take a list that the next integration is not on.
    """
    try:
        float(state)
    except ValueError:
        return True
    return False


def redact_text(text: str) -> str:
    """Mask token-shaped content in `text` and cut it to `MAX_TEXT_LENGTH` characters.

    A text that is too long is first cut back to the last whole word that fits. A token cut in
    half could slip under a length rule, so half a word never reaches the rules, or the reader.
    """
    fits = len(text) <= MAX_TEXT_LENGTH
    masked = text if fits else _whole_words(text[:MAX_TEXT_LENGTH])
    for pattern, replacement in MASKING_RULES:
        masked = pattern.sub(replacement, masked)
    if fits and len(masked) <= MAX_TEXT_LENGTH:
        return masked
    # A mask can be longer than what it hides, so the length is checked again. This cut can
    # split a mask, never a token.
    return masked[: MAX_TEXT_LENGTH - len(_ELLIPSIS)] + _ELLIPSIS


def _whole_words(head: str) -> str:
    """Drop the last, possibly partial, word of a text that was cut. Nothing is left of one word."""
    return head[: max(0, *(head.rfind(space) for space in " \n\t"))]


def is_served(entity: Entity | None) -> bool:
    """Whether an entity's states, past and present, may be shown at all.

    Not those that record where somebody is (`OCCUPANCY_DOMAINS`, an alarm panel, anything the
    Companion app reports): a stolen or manipulated operator key must not be a week of who was
    at home. A row about no entity is served.
    """
    return entity is None or (
        entity.domain not in _OCCUPANCY_DOMAINS and entity.ref.platform not in OCCUPANCY_PLATFORMS
    )


def client_row(client: Client) -> Row:
    """Who holds a key, and nothing about the key: id, kind, scopes, area, suspended.

    Built field by field on purpose. Whatever a client entry gains later (a limit, an expiry,
    anything about its keys) stays inside the server until somebody adds it here.
    """
    return {
        "id": client.client_id,
        "kind": client.kind.value,
        "scopes": sorted(scope.value for scope in client.scopes),
        "area": client.area,
        "suspended": client.suspended,
    }


def _word(member: StrEnum | None) -> str | None:
    return None if member is None else member.value


def explanation_row(explanation: PolicyExplanation, admission: StrEnum | None) -> Row:
    """An explanation as docs/CONTRACTS.md section 3.2 words it, true reason included.

    `admission` is the refusal the named client would meet before policy is even asked (a
    suspended key, a key of another kind), so that "approved" is never the whole answer for a
    client that cannot call at all. Ids, rules and numbers only: nothing here is free text.
    """
    verdicts: list[Row] = []
    for verdict in explanation.verdicts:
        row: Row = {"entity_id": verdict.entity_id, "tier": _word(verdict.tier)}
        row["rule"] = verdict.rule.value
        if verdict.rule_id is not None:
            row["rule_id"] = verdict.rule_id
        if verdict.clamp is not None:
            row["clamp_id"] = verdict.clamp.clamp_id
        verdicts.append(row)
    detail: Row = {
        "outcome": explanation.outcome.value,
        "tier": _word(explanation.tier),
        "reason": _word(explanation.reason),
        "confirmation": _word(explanation.confirmation),
        "admission": _word(admission),
        "services": [service.dotted for service in explanation.services],
        "verdicts": verdicts,
        "policy_serial": explanation.policy_serial,
    }
    adjustment = explanation.adjustment
    if adjustment is not None:
        detail["adjustment"] = {
            "clamp_id": adjustment.clamp_id,
            "requested": adjustment.requested,
            "applied": adjustment.applied,
        }
    return detail


class Redactor:
    """Builds the rows of ONE operator result, and counts what it had to change on the way.

    Identifiers this server or the owner chose (entity ids, areas, labels, platforms) pass as
    they are. Everything else that is text goes through `redact_text`.

    Attributes:
        changed: How many values were dropped by the allow-list, masked or cut so far. It is
            reported as `redacted` in the `operator.read` log line; the values never are.
    """

    def __init__(self) -> None:
        self.changed = 0

    def text(self, text: str) -> str:
        """Return `redact_text(text)`, counting it when that changed anything."""
        safe = redact_text(text)
        if safe != text:
            self.changed += 1
        return safe

    def attributes(self, attributes: JsonObject) -> dict[str, JsonValue]:
        """Return `allowed_attributes(attributes)`, counting every dropped or masked value."""
        kept = allowed_attributes(attributes)
        masked = sum(1 for name, value in kept.items() if value != attributes[name])
        self.changed += len(attributes) - len(kept) + masked
        return kept

    def entity_row(self, entity: Entity) -> Row:
        """One registry entry. Some integrations build a unique id around a webhook id."""
        return {
            "entity_id": entity.entity_id,
            "name": self.text(entity.name),
            "platform": entity.ref.platform,
            "unique_id": self.text(entity.ref.unique_id),
            "area": entity.area_id,
            "labels": sorted(entity.labels),
            "device_class": entity.device_class,
        }

    def state_row(self, state: EntityState) -> Row:
        """What an entity is now: its state as text, and the attributes on the allow-list."""
        return {
            "state": self.text(state.state),
            "last_changed": state.last_changed.isoformat(),
            "attributes": self.attributes(state.attributes),
        }

    def area_row(self, area: Area) -> Row:
        """One area of the house."""
        aliases = [self.text(alias) for alias in area.aliases]
        return {"area_id": area.area_id, "name": self.text(area.name), "aliases": aliases}

    def history_row(self, sample: StateSample) -> Row:
        """One state change. A text sensor's state can be anything somebody sent it."""
        return {
            "entity_id": sample.entity_id,
            "state": self.text(sample.state),
            "at": sample.at.isoformat(),
        }

    def logbook_row(self, line: LogbookEntry) -> Row:
        """One logbook line; its message is third-party text."""
        row: Row = {
            "at": line.at.isoformat(),
            "name": self.text(line.name),
            "message": self.text(line.message),
        }
        if line.entity_id is not None:
            row["entity_id"] = line.entity_id
        return row

    def system_log_row(self, entry: SystemLogEntry) -> Row:
        """One system log entry; source and message are third-party text."""
        return {
            "at": entry.at.isoformat(),
            "level": entry.level.value,
            "source": self.text(entry.source),
            "message": self.text(entry.message),
            "count": entry.count,
        }

    def audit_row(self, record: AuditRecord) -> Row:
        """One audit record in its own wire form, with the two fields a CLIENT wrote masked.

        What somebody said in a room, and the session id a node chose (any 128 characters), are
        the only free text a record holds. Everything else in it is this server's own.
        """
        row = record.to_wire()
        if record.text is not None:
            row["text"] = self.text(record.text)
        if record.session_id is not None:
            row["session_id"] = self.text(record.session_id)
        return row
