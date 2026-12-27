"""key_alone_reach: every entity and routine each key can MOVE with NO witness, for review.

The list is produced by ASKING a `PolicyExplainer`, never by re-implementing its rules, so a key
the engine lets reach too far shows up as a line. What cannot be listed raises `ReachError`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType

from haso_house.domain import (
    ACTUATABLE_DOMAINS,
    CLAMPED_KEY_ALONE_SERVICES,
    ENTRY_POINTS,
    GROUP_PLATFORM,
    ActionKind,
    Client,
    ClientConfirm,
    ConfirmationKind,
    DecisionId,
    DecisionOutcome,
    Entity,
    EntityAction,
    EntityLimits,
    EntryPoint,
    EntryPointSpec,
    HasoError,
    HouseService,
    HouseSnapshot,
    LightLook,
    LookPart,
    ManyWithoutWitness,
    NumericClamp,
    PolicyDocument,
    PolicyExplanation,
    ProposedAction,
    ProposedWork,
    ReachEntry,
    Routine,
    RoutineRun,
    Tier,
    TurnClaims,
    VerdictRule,
    serves,
)
from haso_house.ports import IdSource, PolicyExplainer

_PROBE_VALUES: Mapping[ActionKind, float | str] = MappingProxyType(
    {
        ActionKind.SET_BRIGHTNESS: 50.0,
        ActionKind.SET_TEMPERATURE: 20.0,
        ActionKind.SET_HVAC_MODE: "heat",
        ActionKind.SET_VOLUME: 20.0,
        ActionKind.SET_POSITION: 50.0,
    }
)
"""The value a hypothetical action carries, for the kinds that are meaningless without one.

The list prints a clamp's bounds, not the probe. A new `ActionKind` that takes a value needs a
line here, or its reach would go unasked; the golden reach list is the net for that.
"""

_PROBE_LOOKS: tuple[LightLook, ...] = (LightLook(color_temp=4000.0), LightLook(color=(255, 0, 0)))
"""What `set_light` is asked with: a colour temperature, then a colour, one at a time, so that a
line says which of the two a key reaches alone. Its brightness is `set_brightness`'s question."""

ANY_COLOR = "any colour"
"""The bounds a line prints for a light whose colour a key may set alone (`colors.key_alone`)."""


class ReachError(HasoError):
    """The explainer put something within reach that the list cannot state truthfully.

    Generation fails rather than drop the line or print a volume or set-point with no bounds.
    """


class KeyAloneReach:
    """Generates `key_alone_reach` by questioning a `PolicyExplainer`.

    Every question is asked as a clean turn that began with a wake word (`TurnClaims.attended`), so
    the answer shows the tier and not an incidental taint or soft confirmation.
    """

    def __init__(self, explainer: PolicyExplainer, ids: IdSource) -> None:
        self._explainer = explainer
        self._ids = ids

    def generate(
        self, clients: Sequence[Client], document: PolicyDocument, snapshot: HouseSnapshot
    ) -> tuple[ReachEntry, ...]:
        """List every (client, entity, service) a key can use with no witness, in review order.

        A client not admitted to `act` or to `run_routine` has no reach through that tool.
        Raises `ReachError` when something within reach cannot be listed.
        """
        found: set[ReachEntry] = set()
        for client in clients:
            if _admitted(client, ENTRY_POINTS[EntryPoint.ACT]):
                found.update(self._entity_reach(client, snapshot))
            if _admitted(client, ENTRY_POINTS[EntryPoint.RUN_ROUTINE]):
                found.update(self._routine_reach(client, document, snapshot))
        return tuple(sorted(found, key=_review_order))

    def _entity_reach(self, client: Client, snapshot: HouseSnapshot) -> Iterator[ReachEntry]:
        for entity_id in sorted(snapshot.entities):
            entity = snapshot.entities[entity_id]
            if entity.domain not in ACTUATABLE_DOMAINS or entity.ref.platform == GROUP_PLATFORM:
                continue  # a group is judged as its members, and each of them has its own lines
            for work in (probe for kind in ActionKind for probe in _probes(kind, entity)):
                explanation = self._ask(client, EntryPoint.ACT, work, snapshot)
                if _within_reach(explanation, client, f"{work.kind.value} on {entity_id}"):
                    yield from _entity_entries(client, entity, explanation, work)

    def _routine_reach(
        self, client: Client, document: PolicyDocument, snapshot: HouseSnapshot
    ) -> Iterator[ReachEntry]:
        for routine in document.routines:
            work = RoutineRun(routine.routine_id)
            explanation = self._ask(client, EntryPoint.RUN_ROUTINE, work, snapshot)
            if _within_reach(explanation, client, f"routine {routine.routine_id}"):
                yield from _routine_entries(client, routine, explanation, snapshot)

    def _ask(
        self, client: Client, tool: EntryPoint, work: ProposedWork, snapshot: HouseSnapshot
    ) -> PolicyExplanation:
        proposal = ProposedAction(
            decision_id=DecisionId(self._ids.new_id()),
            client=client,
            tool=tool,
            claims=TurnClaims.attended(),
            session_tainted=False,
            work=work,
        )
        return self._explainer.explain(proposal, snapshot)


def render_reach(entries: Sequence[ReachEntry]) -> str:
    """Render a reach list as text a person can review and a test can compare byte for byte.

    One self-contained line per entry: `<client> <entity> <service> <rule>`, then ` [<bounds>]`
    when a clamp bounds the value and ` via <routine>` when a routine reaches it. Entries are
    deduplicated and sorted; no entries render as the empty string.
    """
    ordered = sorted(set(entries), key=_review_order)
    return "".join(f"{_line(entry)}\n" for entry in ordered)


def request_caps(client: Client, limits: EntityLimits) -> str:
    """How much of its reach ONE request of `client` may touch: the caps as that client meets them.

    A client with no witness set up is told apart: whether more than the key-alone cap is ASKED
    about (and how much a yes then opens) or refused is the owner's `many_without_witness`.
    """
    met = limits.lowered_to(client.key_alone.max_entities)
    alone = f"at most {met.key_alone_max_entities} in one request"
    if client.witness_pin is not None:
        return f"{alone} ({met.witness_max_entities} with a witness)"
    asks = met.many_without_witness is ManyWithoutWitness.ASK
    if asks and met.most_on_a_yes > met.key_alone_max_entities:
        more = f"more is asked about, up to {met.most_on_a_yes} after a yes"
    else:
        more = "more is refused"
    return f"{alone}; {more} (no witness is set up)"


def own_rules(client: Client) -> str:
    """What the client's own `confirm` and `routines` say, for its owner; empty without either.

    A question takes nothing off the reach list: whoever holds the key can say yes to it.
    """
    said: list[str] = []
    if client.confirm is not None:
        what = "every routine" if client.confirm is ClientConfirm.ROUTINES else "everything"
        said.append(f"it is asked first before {what}")
    if client.routines is not None:
        listed = ", ".join(sorted(client.routines))
        said.append(f"its only routines: {listed}" if listed else "it has no routine")
    return "; ".join(said)


def _probes(kind: ActionKind, entity: Entity) -> tuple[EntityAction, ...]:
    """What `kind` is asked with on `entity`: one probe, or one per part of a look."""
    named = frozenset({entity.entity_id})
    if kind is ActionKind.SET_LIGHT:
        return tuple(
            EntityAction(kind, (entity,), named_ids=named, look=look) for look in _PROBE_LOOKS
        )
    return (EntityAction(kind, (entity,), _PROBE_VALUES.get(kind), named_ids=named),)


def _admitted(client: Client, tool: EntryPointSpec) -> bool:
    # Admission stands in front of the engine, and the explainer knows nothing of it. The fast
    # path proposes the same work as `act` and is admitted exactly as `act` is.
    return serves(tool.mount, client.kind) and client.has_scope(tool.scope)


def _within_reach(explanation: PolicyExplanation, client: Client, asked: str) -> bool:
    if explanation.tier is not Tier.KEY_ALONE:
        return False
    if explanation.outcome is DecisionOutcome.APPROVED:
        return True
    if explanation.outcome is not DecisionOutcome.NEEDS_CONFIRMATION:
        return False
    if explanation.confirmation is None:
        # Only an explicit WITNESS shows that the key is not enough. An answer that does not
        # say who confirms cannot be read either way, and guessing "out of reach" drops a line.
        raise ReachError(f"{client.client_id}, {asked}: a confirmation of no stated kind")
    # The client answers a SOFT confirmation itself, so a stolen key can say yes to it.
    return explanation.confirmation is not ConfirmationKind.WITNESS


def _entity_entries(
    client: Client, entity: Entity, explanation: PolicyExplanation, work: EntityAction
) -> Iterator[ReachEntry]:
    verdicts = (v for v in explanation.verdicts if v.entity_id == entity.entity_id)
    verdict = next(verdicts, None)
    if verdict is None:
        raise ReachError(f"{client.client_id} reaches {entity.entity_id}, and no verdict says why")
    bounds = None if verdict.clamp is None else _bounds_text(verdict.clamp)
    # What of a look the light is SENT: what was asked, less what it could not take.
    left_out = explanation.left_out.get(entity.entity_id, frozenset[LookPart]())
    sent = frozenset[LookPart]() if work.look is None else work.look.parts - left_out
    if LookPart.COLOR in sent:
        bounds = ANY_COLOR
    for service in _services(client, entity.entity_id, explanation):
        clamped = service in CLAMPED_KEY_ALONE_SERVICES or LookPart.COLOR_TEMP in sent
        if bounds is None and clamped:
            raise ReachError(
                f"{client.client_id} reaches {service.dotted} on {entity.entity_id} with no clamp"
            )
        yield ReachEntry(client.client_id, entity.entity_id, service, verdict.rule, bounds)


def _routine_entries(
    client: Client, routine: Routine, explanation: PolicyExplanation, snapshot: HouseSnapshot
) -> Iterator[ReachEntry]:
    script = snapshot.by_ref(routine.script)
    if script is None:
        raise ReachError(
            f"{client.client_id} reaches routine {routine.routine_id}, whose script is not there"
        )
    length = routine.length  # how long a stolen key could ask for
    for service in _services(client, f"routine {routine.routine_id}", explanation):
        yield ReachEntry(
            client.client_id,
            script.entity_id,
            service,
            VerdictRule.KEY_ALONE_ROUTINE,
            bounds=None if length is None else f"{length.least}..{length.most} min",
            routine=routine.routine_id,
        )


def _services(
    client: Client, what: str, explanation: PolicyExplanation
) -> tuple[HouseService, ...]:
    if not explanation.services:
        raise ReachError(f"{client.client_id} reaches {what}, and no service says how")
    return explanation.services


def _bounds_text(clamp: NumericClamp) -> str:
    bounds = f"{_number(clamp.minimum)}..{_number(clamp.maximum)}"
    if clamp.stated_maximum is None or clamp.stated_maximum == clamp.maximum:
        return bounds
    return f"{bounds}, {_number(clamp.stated_maximum)} when stated"


def _number(value: float) -> str:
    # Exact, because a reviewer reads these as THE bounds; a whole number drops its `.0`.
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _review_order(entry: ReachEntry) -> tuple[str, ...]:
    return (
        entry.client_id,
        entry.entity_id,
        entry.service.dotted,
        entry.rule.value,
        entry.routine or "",
        entry.bounds or "",
    )


def _line(entry: ReachEntry) -> str:
    line = f"{entry.client_id} {entry.entity_id} {entry.service.dotted} {entry.rule.value}"
    if entry.bounds is not None:
        line += f" [{entry.bounds}]"
    if entry.routine is not None:
        line += f" via {entry.routine}"
    return line
