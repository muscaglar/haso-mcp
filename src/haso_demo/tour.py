"""A scripted tour of the server's rules, run against Elm Cottage in a few seconds.

Each step is one request a voice node or an operator could send, and what the server answered.
Time is virtual (a `FakeClock`), so the step that waits for a button press takes no real time,
and the confirm button is pressed by the tour itself.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO, cast

from haso_demo.client import OPERATOR, DemoClient, Reply, claims, running
from haso_demo.cottage import DemoCottage, demo_settings
from haso_house.audit import AUDIT_FILE
from haso_house.domain import EntityId
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeClock,
    RecordingTelemetry,
)

_SETTLED_S = 30.0
"""Virtual seconds the house lives before the tour begins: a button counts once it has rested."""

_REAL_LIMIT_S = 10.0
"""Real seconds the tour waits for the answer to the retry, so that it can never hang."""

_TURN = claims("tour-1")
"""A clean conversation of the kitchen node that began with a wake word."""


class Tour:
    """Runs the steps and writes what happened, in plain words, to `out`."""

    def __init__(self, out: TextIO) -> None:
        """Write the tour to `out`."""
        self._out = out
        self._clock = FakeClock()
        self._step = 0

    async def run(self) -> None:
        """Start the server over a fresh Elm Cottage, walk through the steps, and stop it."""
        with tempfile.TemporaryDirectory(prefix="haso-demo-") as data_dir:
            settings = demo_settings(Path(data_dir))
            cottage = DemoCottage.build(settings, self._clock, telemetry=RecordingTelemetry())
            async with running(cottage.container.app):
                await self._clock.advance(_SETTLED_S)
                client = DemoClient(cottage.container.app)
                await self._key_alone(client, cottage)
                await self._witness(client, cottage)
                await self._refusals(client)
                await self._operator(client)
            self._audit(Path(data_dir) / AUDIT_FILE)

    async def _key_alone(self, client: DemoClient, cottage: DemoCottage) -> None:
        self._title("A key alone: the kitchen speaker turns on its own room's lights")
        reply = await client.call(
            KITCHEN_NODE_KEY,
            "act",
            _act("turn_on", "k-1", area="kitchen", domain="light"),
            turn=_TURN,
        )
        self._answer(reply, "changed")
        self._note(f"light.kitchen_ceiling is now {_state(cottage, Elm.kitchen_ceiling)}.")

    async def _witness(self, client: DemoClient, cottage: DemoCottage) -> None:
        self._title("A WITNESS action: the lounge blind needs the kitchen's confirm button")
        blind = _act("open", "k-2", entity_ids=[Elm.lounge_blind])
        first = await client.call(KITCHEN_NODE_KEY, "act", blind, turn=_TURN)
        self._answer(first)
        self._note(f"Nothing has moved yet: the blind is {_state(cottage, Elm.lounge_blind)}.")
        retry = asyncio.ensure_future(
            client.call(KITCHEN_NODE_KEY, "act", blind, turn=_TURN, state=first.state)
        )
        await self._clock.advance(1.0)  # the node retries; the server holds the call
        cottage.house.press(Elm.kitchen_button)  # a person presses the button in the kitchen
        # The press wakes the held retry at once: no virtual time passes while the audit trail,
        # a real file, is written.
        final = await asyncio.wait_for(retry, _REAL_LIMIT_S)
        self._note("The confirm button in the kitchen is pressed; the node's retry is answered:")
        self._answer(final, "changed")
        self._note(f"The blind is now {_state(cottage, Elm.lounge_blind)}.")

    async def _refusals(self, client: DemoClient) -> None:
        self._title("NEVER: the front door lock is refused for every client, whatever it says")
        door = _act("turn_on", "k-3", entity_ids=[Elm.front_door])
        self._answer(await client.call(KITCHEN_NODE_KEY, "act", door, turn=_TURN), "blocked")

        self._title("Taint: a conversation that has read web pages cannot act")
        tainted = claims("tour-2", tainted=True)
        light = _act("turn_off", "k-4", entity_ids=[Elm.kitchen_ceiling])
        self._answer(await client.call(KITCHEN_NODE_KEY, "act", light, turn=tainted))

        self._title("No oracle: out of reach looks exactly like absent")
        lounge = claims("lounge-1")
        real = _act("turn_on", "l-1", entity_ids=[Elm.kitchen_ceiling])
        made_up = _act("turn_on", "l-2", entity_ids=["light.no_such_light"])
        hidden = await client.call(LOUNGE_NODE_KEY, "act", real, turn=lounge)
        absent = await client.call(LOUNGE_NODE_KEY, "act", made_up, turn=lounge)
        self._note("The lounge speaker asks for the kitchen ceiling light, which exists:")
        self._answer(hidden)
        self._note("and for a light that does not exist:")
        self._answer(absent)
        same = hidden.envelope == absent.envelope
        self._note(f"The two answers are {'identical' if same else 'DIFFERENT'}.")

    async def _operator(self, client: DemoClient) -> None:
        self._title("The operator mount reads; it has no tool that acts")
        tools = await client.tool_names(LAPTOP_KEY, OPERATOR)
        self._note(f"The laptop's key opens: {', '.join(tools)}.")
        self._note(f"Any tool that changes the house among them: {'act' in tools}.")

    def _audit(self, path: Path) -> None:
        self._title(f"The audit trail: {AUDIT_FILE}, written before anything ran")
        kinds = Counter(_kind(line) for line in path.read_text(encoding="utf-8").splitlines())
        for kind, count in sorted(kinds.items()):
            self._note(f"{count:3} {kind} record{'s' if count != 1 else ''}")

    def _title(self, text: str) -> None:
        self._step += 1
        self._out.write(f"\n{self._step}. {text}\n")

    def _answer(self, reply: Reply, *shown: str) -> None:
        self._note(f"-> {reply.outcome}")
        if reply.say:
            self._note(f'   says: "{reply.say}"')
        for name in shown:
            if name in reply.detail:
                self._note(f"   {name}: {_listed(reply.detail[name])}")

    def _note(self, text: str) -> None:
        self._out.write(f"   {text}\n")


def _act(action: str, key: str, **targets: Any) -> dict[str, Any]:
    """The arguments of one `act` call."""
    return {"action": action, "targets": targets, "idempotency_key": key}


def _state(cottage: DemoCottage, entity_id: EntityId) -> str:
    """What the HOUSE holds for an entity: what really happened."""
    state = cottage.house.state_of(entity_id)
    return "unknown" if state is None else state.state


def _listed(value: object) -> str:
    if isinstance(value, list):
        items = cast("list[object]", value)
        return ", ".join(str(item) for item in items)
    return str(value)


def _kind(line: str) -> str:
    record: Mapping[str, Any] = json.loads(line)
    return str(record.get("kind", "?"))
