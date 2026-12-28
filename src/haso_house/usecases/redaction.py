"""Redaction: everything that decides what an operator result may carry out of the server.

Attributes pass an ALLOW-list, third-party text is masked, cut and marked, and a person's trail is
not shown at all. The masking is a net under the allow-list, not a proof. No I/O.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum

from haso_house.domain import (
    ATTRIBUTE_ALLOW_LIST,
    OCCUPANCY_DOMAINS,
    OCCUPANCY_PLATFORMS,
    THIRD_PARTY_ATTRIBUTES,
    Area,
    AuditRecord,
    Client,
    Entity,
    EntityId,
    EntityState,
    HouseSnapshot,
    JsonObject,
    JsonValue,
    LogbookEntry,
    PolicyExplanation,
    StateSample,
    SystemLogEntry,
    left_out_detail,
)

type Row = dict[str, JsonValue]
"""One JSON object of an operator result."""

MAX_TEXT_LENGTH = 500
"""Most characters of any one text an operator result carries."""

MASK = "[redacted]"
"""What token-shaped content is replaced with."""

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
# How Home Assistant spells an object id (`kitchen_strip_2_segment_1`): lower-case words of at
# most 16 characters joined by `_`. A system log names the entity at fault nowhere else, so such a
# name is kept; a token has a capital, a `-`, or one long unbroken run.
_SNAKE_NAME = rf"[a-z0-9]{{1,16}}+(?:_[a-z0-9]{{1,16}}+)++(?![{_OPAQUE}])"
# A value in quotes runs to the quote that closes it, spaces and all; a bare one to the next gap.
_QUOTED = r'"[^"\r\n]*+"?' + "|" + r"'[^'\r\n]*+'?"
_VALUE = _QUOTED + r"""|[^\s&,;"']++"""

type _Replacement = str | Callable[[re.Match[str]], str]


def _safe_url(found: re.Match[str]) -> str:
    """Return a URL without the two places its secrets travel in: credentials and query.

    All before the LAST `@` goes (a password may hold `/`, `?` or `#`), and ALL after `?` or `#`:
    signed links name their parameters as they please.
    """
    scheme, _, rest = found.group().partition("://")
    _, at, address = rest.rpartition("@")
    address, *query = _QUERY_START.split(address, maxsplit=1)
    return f"{scheme}://{MASK if at else ''}{at}{address}" + (f"?{MASK}" if query else "")


def _without_query(found: re.Match[str]) -> str:
    """Return a relative URL or a bare address without what follows its `?` or `#`.

    A word that merely holds a mark ("#3", "what?now") has no `/` before and no `=` after: kept.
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
    # The last two look-aheads ask for a digit and for a letter somewhere in the run.
    (
        re.compile(
            rf"(?<![{_OPAQUE}])(?!{_SNAKE_NAME})"
            rf"(?=[A-Za-z_-]*+\d)(?=[0-9_-]*+[A-Za-z])[{_OPAQUE}]{{32,}}+"
        ),
        MASK,
    ),
)
"""The masking rules, applied in this order: a pattern, and what replaces a match.

Third parties write the text, so every rule must take time LINEAR in its input (bounded or
possessive repetitions): one that backtracks would let a hostile logbook stall the event loop.
"""


def allowed_attributes(attributes: JsonObject) -> dict[str, JsonValue]:
    """Return the attributes an operator may see: allow-listed names, plain values, masked text.

    A list or an object under an allow-listed name is dropped too: the list was not reviewed for it.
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
    """Whether the attributes hold text a third party wrote, which marks a result `untrusted`."""
    return not THIRD_PARTY_ATTRIBUTES.isdisjoint(attributes.keys())


def state_is_text(state: str) -> bool:
    """Whether a state has to be read as data too: every state that is not a plain number.

    Telling a text sensor's state from "on" would take a list the next integration is not on.
    """
    try:
        float(state)
    except ValueError:
        return True
    return False


def redact_text(text: str) -> str:
    """Mask token-shaped content in `text` and cut it to `MAX_TEXT_LENGTH` characters.

    Too long a text is first cut back to a whole word: half a token could slip under a length rule.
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
    """Whether an entity's states may be shown at all: never a person's trail. None is served.

    Nor what the owner labelled `haso_private`: the last sentence a speaker heard is a sensor like
    any other to this server, until somebody who knows says so.
    """
    return entity is None or not (
        entity.is_private
        or entity.domain in OCCUPANCY_DOMAINS
        or entity.ref.platform in OCCUPANCY_PLATFORMS
    )


_TRIGGERED = "triggered"
_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


def _says_who(message: str, house: HouseSnapshot) -> bool:
    """Whether a logbook message says that an automation ran because of something not served.

    Home Assistant writes the trigger out: "triggered by numeric state of zone.home", or by
    "person.ana entering Home". FAIL CLOSED: an id the mirror does not know counts as well.
    """
    if not message.startswith(f"{_TRIGGERED} by "):
        return False
    words = (word.strip(",.:;()'\"") for word in message.split())
    named = [house.entity(EntityId(word)) for word in words if _ENTITY_ID.fullmatch(word)]
    return any(entity is None or not is_served(entity) for entity in named)


def client_row(client: Client) -> Row:
    """Who holds a key, and nothing about the key: id, kind, scopes, area, suspended.

    With what narrows it (`confirm`, `routines`) where its entry says so. Built field by field, so
    that whatever a client entry gains later stays inside the server.
    """
    row: Row = {
        "id": client.client_id,
        "kind": client.kind.value,
        "scopes": sorted(scope.value for scope in client.scopes),
        "area": client.area,
        "suspended": client.suspended,
    }
    if client.confirm is not None:
        row["confirm"] = client.confirm.value
    if client.routines is not None:
        row["routines"] = sorted(client.routines)
    return row


def _word(member: StrEnum | None) -> str | None:
    return None if member is None else member.value


def explanation_row(explanation: PolicyExplanation, admission: StrEnum | None) -> Row:
    """An explanation as docs/CONTRACTS.md section 3.2 words it, true reason included.

    `admission` is the refusal the named client would meet before policy is even asked.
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
    if explanation.left_out:
        detail["left_out"] = left_out_detail(explanation.left_out)
    return detail


class Redactor:
    """Builds the rows of ONE operator result, and counts what it had to change on the way.

    Identifiers this server or the owner chose pass as they are; all other text is redacted.
    `changed` is how many values were dropped, masked or cut so far; the values are never logged.
    `transcripts` says whether the caller may read what people SAID (scope `operator:transcripts`);
    `text_served` whether any of it left in this result.
    """

    def __init__(self, *, transcripts: bool = False) -> None:
        self.changed = 0
        self.text_served = False
        self._transcripts = transcripts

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

    def logbook_row(self, line: LogbookEntry, house: HouseSnapshot) -> Row:
        """One logbook line; its message is third-party text.

        What triggered an automation is left out where it is itself not served: when the house
        emptied is no operator's business, whichever entity it is asked through.
        """
        message = line.message
        if _says_who(message, house):
            message = _TRIGGERED
            self.changed += 1
        row: Row = {
            "at": line.at.isoformat(),
            "name": self.text(line.name),
            "message": self.text(message),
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

        What was said in a home is personal: without `transcripts` the `text` stays inside, and
        `text_digest` is what still joins the record to the others.
        """
        row = record.to_wire()
        if record.text is not None:
            if self._transcripts:
                row["text"] = self.text(record.text)
                self.text_served = True
            else:
                del row["text"]
                row["text_withheld"] = True
                self.changed += 1
        if record.session_id is not None:
            row["session_id"] = self.text(record.session_id)
        return row
