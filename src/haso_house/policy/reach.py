"""key_alone_reach: everything each key can do with NO witness, generated and rendered for review.

The list answers "what could somebody do with this key if it were stolen?", and reviewing it is
the acceptance test of the tier model. It is therefore produced by ASKING the policy engine, never
by re-implementing its rules: for every client admitted to the tool at all, every entity a
service of the frozen table could target, and every action kind, the generator puts a
hypothetical single-entity `act` to the `PolicyExplainer`, and one `run_routine` per routine. It
does not look at the areas and the shared set of the client's entry first. If the engine ever
let a key reach further than it should, the extra line appears here, where a person reads it.

A line is only useful if the list is complete, so the generator never drops what it cannot state:
an answer it cannot read, or cannot turn into a truthful line, raises `ReachError`.

Only a `PolicyExplainer` is needed for any of this. It describes a decision and cannot make one,
so this module holds nothing that could act: no executor, no challenge ledger, no approval.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.clients import Client
from haso_house.domain.decisions import (
    DecisionOutcome,
    EntityAction,
    PolicyExplanation,
    ProposedAction,
    ProposedWork,
    ReachEntry,
    RoutineRun,
    VerdictRule,
)
from haso_house.domain.entities import Entity
from haso_house.domain.entry_points import ENTRY_POINTS, EntryPoint, EntryPointSpec, serves
from haso_house.domain.errors import HasoError
from haso_house.domain.ids import DecisionId
from haso_house.domain.policy_rules import (
    CLAMPED_KEY_ALONE_SERVICES,
    NumericClamp,
    PolicyDocument,
    Routine,
)
from haso_house.domain.services import HouseService
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TurnClaims
from haso_house.ports.actuation_path import PolicyExplainer
from haso_house.ports.ids import IdSource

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

Any value the frozen service table accepts will do: a clamp brings the number inside its bounds
and the BOUNDS are what the list prints, not the probe. A new `ActionKind` that takes a value
needs a line here, or its reach would go unasked; the golden reach list is the net for that.
"""

_ACTUATABLE_DOMAINS = frozenset(service.domain for service in HouseService)
"""Domains some service of the frozen table can target. No call can name any other entity."""


class ReachError(HasoError):
    """The explainer put something within reach that the list cannot state truthfully.

    Leaving the line out would make the list look complete when it is not, and printing a volume
    or set-point line with no bounds would hide exactly what a reviewer looks for. Either way the
    explainer has broken its own contract, so the generation fails instead.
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

        Args:
            clients: Every client of clients.yaml. One that is not admitted to `act` or to
                `run_routine` (an operator, an automation, a suspended node) is not asked about
                that tool and has no reach through it.
            document: The policy in force; its routines are asked about one by one.
            snapshot: The house to ask about, handed to the explainer unchanged.

        Raises:
            ReachError: The explainer placed something within reach that cannot be listed.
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
            if entity.domain not in _ACTUATABLE_DOMAINS:
                continue
            for kind in ActionKind:
                work = EntityAction(
                    kind, (entity,), _PROBE_VALUES.get(kind), named_ids=frozenset({entity_id})
                )
                explanation = self._ask(client, EntryPoint.ACT, work, snapshot)
                if _within_reach(explanation, client, f"{kind.value} on {entity_id}"):
                    yield from _entity_entries(client, entity, explanation)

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

    One self-contained line per entry, so that `grep kitchen-node` is the list of one key and a
    diff line needs no context: `<client> <entity> <service> <rule>`, then ` [<bounds>]` when a
    clamp bounds the value and ` via <routine>` when a routine reaches it. Entries are
    deduplicated and sorted, whatever order they arrive in; no entries render as the empty string.
    """
    ordered = sorted(set(entries), key=_review_order)
    return "".join(f"{_line(entry)}\n" for entry in ordered)


def _admitted(client: Client, tool: EntryPointSpec) -> bool:
    # Admission stands in front of the engine and the explainer knows nothing of it: a key of a
    # kind the tool's mount does not serve, a suspended client or one without the tool's scope
    # never gets as far as a policy decision. Each tool is asked about on its OWN catalogue
    # entry. The fast path proposes the same work as `act` and is admitted exactly as `act` is.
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
    client: Client, entity: Entity, explanation: PolicyExplanation
) -> Iterator[ReachEntry]:
    verdicts = (v for v in explanation.verdicts if v.entity_id == entity.entity_id)
    verdict = next(verdicts, None)
    if verdict is None:
        raise ReachError(f"{client.client_id} reaches {entity.entity_id}, and no verdict says why")
    bounds = None if verdict.clamp is None else _bounds_text(verdict.clamp)
    for service in _services(client, entity.entity_id, explanation):
        if bounds is None and service in CLAMPED_KEY_ALONE_SERVICES:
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
    for service in _services(client, f"routine {routine.routine_id}", explanation):
        yield ReachEntry(
            client.client_id,
            script.entity_id,
            service,
            VerdictRule.KEY_ALONE_ROUTINE,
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
