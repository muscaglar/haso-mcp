"""The NEVER list: what no client, operators included, can ever actuate.

This is a security contract. The rules are evaluated twice, independently: by the policy engine
when it places a request in a tier, and again by the lowest actuation layer just before a frame
leaves for Home Assistant. Both call `NeverRules.match` on the same object, which is why the rule
data and its matching logic live here, below both of them.

Rules are keyed by what survives a rename: domain, device class, label, integration platform and
unique id. An entity id is never a key, because the owner can change it in the user interface.
"""

from __future__ import annotations

from dataclasses import dataclass

from haso_house.domain.entities import Entity
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId

CRITICAL_LABEL = LabelId("critical_power")
"""Entities carrying this label are NEVER actuated (the plug the server itself runs from)."""

NEVER_SERVICE_DOMAINS = frozenset(
    {
        "alarm_control_panel",
        "automation",
        "backup",
        "button",
        "camera",
        "device_tracker",
        "hassio",
        "homeassistant",
        "lock",
        "matter",
        "mqtt",
        "python_script",
        "rest_command",
        "shell_command",
        "siren",
        "update",
        "valve",
        "zha",
        "zwave_js",
    }
)
"""Service domains the actuation path must never emit.

None of them appears in `HouseService`, so they are unrepresentable rather than merely refused; a
test asserts the two sets stay disjoint. Widening `HouseService` into one of these is a contract
break. `zha`, `matter`, `zwave_js` and `mqtt` are here because their services pair new devices
or publish arbitrary messages.
"""


@dataclass(frozen=True, slots=True)
class NeverRule:
    """One entry of the NEVER list. An entity matches when EVERY given criterion holds.

    Attributes:
        rule_id: Stable name, shown in audit records and in `policy_explain`.
        domain: Entity domain (`lock`).
        device_classes: Any of these device classes (`garage`, `door`, `gate`).
        unclassified: With `device_classes`: ALSO match an entity that has no device class at
            all. A device class comes from a state attribute or an owner override and can be
            missing, so a rule that protects by device class must fail closed without one.
        label: This label is among the entity's effective labels.
        platform: Integration platform; with `unique_id` it pins one entity through renames.
        unique_id: Requires `platform`.

    Raises:
        InvalidValueError: No criterion at all, or a unique id without its platform.
    """

    rule_id: str
    domain: str | None = None
    device_classes: frozenset[str] = frozenset()
    unclassified: bool = False
    label: LabelId | None = None
    platform: str | None = None
    unique_id: str | None = None

    def __post_init__(self) -> None:
        if not (self.domain or self.device_classes or self.label or self.platform):
            raise InvalidValueError(f"never rule {self.rule_id!r} would match every entity")
        if self.unique_id is not None and self.platform is None:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unique_id needs a platform")
        if self.unclassified and not self.device_classes:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unclassified needs classes")

    def matches(self, entity: Entity) -> bool:
        """Whether `entity` falls under this rule."""
        return (
            (self.domain is None or entity.domain == self.domain)
            and self._matches_device_class(entity.device_class)
            and (self.label is None or self.label in entity.labels)
            and (self.platform is None or entity.ref.platform == self.platform)
            and (self.unique_id is None or entity.ref.unique_id == self.unique_id)
        )

    def _matches_device_class(self, device_class: str | None) -> bool:
        if not self.device_classes:
            return True
        return device_class in self.device_classes or (self.unclassified and device_class is None)


BUILT_IN_NEVER: tuple[NeverRule, ...] = (
    NeverRule("builtin.lock", domain="lock"),
    NeverRule("builtin.alarm_panel", domain="alarm_control_panel"),
    NeverRule(
        "builtin.entry_cover",
        domain="cover",
        device_classes=frozenset({"garage", "door", "gate"}),
        unclassified=True,
    ),
    NeverRule("builtin.camera", domain="camera"),
    NeverRule("builtin.device_tracker", domain="device_tracker"),
    NeverRule("builtin.person", domain="person"),
    NeverRule("builtin.siren", domain="siren"),
    NeverRule("builtin.valve", domain="valve"),
    NeverRule("builtin.button", domain="button"),
    NeverRule("builtin.automation", domain="automation"),
    NeverRule("builtin.update", domain="update"),
    NeverRule("builtin.critical_power", label=CRITICAL_LABEL),
)
"""The hard-coded part of the NEVER list. policy.yaml can add rules; nothing can remove these.

House-specific entries (an intercom's door release, say) are added in policy.yaml by domain,
platform and unique id, because no built-in rule can know them.

`builtin.entry_cover` fails closed: a cover with NO device class is treated as a way into the
house until the owner gives it one in Home Assistant (`blind`, `shade`, `curtain`, ...).
"""


@dataclass(frozen=True, slots=True)
class NeverRules:
    """The complete NEVER list: the built-in rules followed by the policy document's additions.

    Build it with `NeverRules.with_additions`; the plain constructor exists for tests of the
    matching logic and does not add the built-in rules.
    """

    rules: tuple[NeverRule, ...]

    @classmethod
    def with_additions(cls, additions: tuple[NeverRule, ...] = ()) -> NeverRules:
        """Return the built-in rules plus `additions`. The built-in rules always come first."""
        return cls(BUILT_IN_NEVER + additions)

    def match(self, entity: Entity) -> NeverRule | None:
        """Return the first rule `entity` falls under, or None when it may be considered."""
        return next((rule for rule in self.rules if rule.matches(entity)), None)
