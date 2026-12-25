"""`haso-mcp init --out DIR`: read the house, and write three drafts for its owner to go on from.

It changes nothing in the house, reads neither a policy nor a clients file, touches no `data_dir`
and leaves no audit record. The drafts are written to a hidden directory first and loaded from
there by the server's own wiring: only when the key would reach exactly the lights that were
surveyed, and `lint` finds nothing wrong, does the directory get its name. So a DIR that exists is
never touched, and one that `init` made is complete.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import tempfile
from collections import Counter
from collections.abc import Generator, Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TextIO

from haso_house import ha
from haso_house.audit import NoAuditLog
from haso_house.domain import Entity, HasoError, HouseSnapshot, JsonValue, printable_line
from haso_house.house_model import HouseModel
from haso_house.keys import KeyMemory
from haso_house.policy import KeyAloneReach, PolicyDocumentError, parse_policy, render_reach
from haso_house.ports import HaLink, IdSource, Telemetry
from haso_mcp.app.container import Container, Overrides
from haso_mcp.app.draft_files import (
    CLIENTS_FILE,
    HOUSEHOLD_FILE,
    POLICY_FILE,
    client_id,
    draft_files,
    in_the_way_told,
    too_many_told,
)
from haso_mcp.app.house_survey import (
    CandidateKind,
    Room,
    Survey,
    called,
    not_meant,
    rooms_told,
    shown,
)
from haso_mcp.app.lint import LintReport
from haso_mcp.app.mirroring import Service, mirrored
from haso_mcp.app.scene_commands import Invocation
from haso_mcp.app.startup import build_telemetry, home_assistant_link
from haso_mcp.config import Settings

HIDDEN_PREFIX = ".haso-mcp-init-"
"""How the directory is called until it gets its name. `.gitignore` knows it: a kill leaves it."""

_POINTED_AT = (POLICY_FILE, CLIENTS_FILE)
_IN_WORDS = {
    CandidateKind.ROUTINE: "scripts",
    CandidateKind.SCENE: "scenes",
    CandidateKind.CALENDAR: "calendars",
    CandidateKind.TODO_LIST: "to-do lists",
}

_NOT_NEEDED = Path(os.devnull)
_WRITTEN_LATER = {"policy_file": _NOT_NEEDED, "clients_file": _NOT_NEEDED, "data_dir": _NOT_NEEDED}
"""The settings every other command needs, and that nobody has before the drafts are written."""


class InitError(HasoError):
    """No draft was written. The message says why, and names no value of the house but an id."""


@dataclass(frozen=True, slots=True)
class _Proof:
    """What the server itself makes of the drafts: its reach list, and what `lint` prints."""

    reach: tuple[str, ...]
    lint: tuple[str, ...]


def configure_init(parser: argparse.ArgumentParser) -> None:
    """Give `init` its arguments: `--out DIR [--room AREA] [--json]`."""
    parser.add_argument("--out", type=Path, required=True, metavar="DIR", help="a NEW directory")
    parser.add_argument(
        "--room", metavar="AREA", help="an area's name or id (default: the one with most lights)"
    )
    parser.add_argument("--json", action="store_true", help="the same report as JSON")


async def init_command(call: Invocation) -> int:
    """Survey the house, write and check the drafts, and report. 0, or a `HasoError` is raised."""
    out: Path = call.args.out
    _refuse_what_exists(out)  # first of all: nobody waits for a house to be told this
    settings = call.settings(_WRITTEN_LATER)
    telemetry = call.overrides.telemetry or build_telemetry(settings)[0]
    link, snapshot = await _read_house(call, settings, telemetry)
    survey = Survey.of(snapshot, call.args.room)
    _refuse_what_no_file_can_name(survey)
    # The link is silent by now. The check asks the snapshot, and sends the house nothing. Nor does
    # a draft take a key out: the memory of it would be written into the drafts' own directory.
    checking = replace(
        call.overrides,
        ha_link=link,
        telemetry=telemetry,
        audit=NoAuditLog(),
        key_source=None,
        key_memory=KeyMemory(call.clock),
        policy=None,
    )
    try:
        proof = await _write(out, survey, _Check(settings, checking, snapshot, call.ids))
    except OSError as error:
        raise InitError(f"{out} cannot be written ({type(error).__name__})") from None
    report = (_as_json if call.args.json else _as_text)(out, survey, proof)
    call.out.write(_as_the_stream_takes_it(report, call.out))
    return 0


def _as_the_stream_takes_it(text: str, out: TextIO) -> str:
    """`text` with a `?` for what the terminal has no way to write: DIR is made by now."""
    encoding = out.encoding or "utf-8"
    return text.encode(encoding, "replace").decode(encoding)


def _refuse_what_exists(out: Path) -> None:
    if os.path.lexists(out):  # a dangling link too: it stands for a place somebody chose
        raise InitError(f"{out} is there already, and init writes over nothing: name a new one")


def _refuse_what_no_file_can_name(survey: Survey) -> None:
    """Held here and not by the loading of the drafts, which could only say `never[1]`."""
    for kept in survey.kept_out:
        rule = {"id": "draft.not_a_lamp", **asdict(kept.entity.ref)}
        try:
            parse_policy({"serial": 1, "never": [rule]})
        except PolicyDocumentError:
            raise InitError(
                f"no draft was written: {kept.entity.entity_id} may be no lamp, and policy.yaml "
                "cannot refuse it, because its unique id or its platform fits in no file. Give it "
                "the label `critical_power` in Home Assistant, which refuses it to every client"
            ) from None


async def _read_house(
    call: Invocation, settings: Settings, telemetry: Telemetry
) -> tuple[HaLink, HouseSnapshot]:
    """One full picture of the house, and the link it came over, which is closed again."""
    services: list[Service] = []
    link = call.overrides.ha_link
    if link is None:
        transport = call.overrides.transport or ha.WebsocketsTransport()
        link = real = home_assistant_link(settings, transport, call.clock, call.ids, telemetry)
        services.append(("link", real.run))
    house = HouseModel(link, call.clock, telemetry)
    services.append(("house-model", house.run))
    async with mirrored(link, house, services, call.clock) as snapshot:
        return link, snapshot


async def _write(out: Path, survey: Survey, check: _Check) -> _Proof:
    """Write the drafts near `out`, prove them there, and only then give them its name."""
    with _hidden_directory(out) as hidden:
        for name, text in draft_files(survey).items():
            (hidden / name).write_text(text, encoding="utf-8")
        proof = await check.prove(hidden, survey)
        _give_its_name(hidden, out)
        return proof


@contextlib.contextmanager
def _hidden_directory(out: Path) -> Generator[Path]:
    """A directory that only its owner may read, where `out` will be; gone if the block raises."""
    near = next(parent for parent in out.absolute().parents if parent.exists())  # one file system
    hidden = Path(tempfile.mkdtemp(prefix=HIDDEN_PREFIX, dir=near))
    try:
        yield hidden
    except BaseException:
        shutil.rmtree(hidden, ignore_errors=True)
        raise


def _give_its_name(hidden: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    _refuse_what_exists(out)  # again: a rename would take the place of an empty directory
    hidden.rename(out)


@dataclass(frozen=True, slots=True)
class _Check:
    """Loads drafts as `serve`, `reach` and `lint` would, and holds them to what was surveyed."""

    settings: Settings
    overrides: Overrides
    snapshot: HouseSnapshot
    ids: IdSource

    async def prove(self, directory: Path, survey: Survey) -> _Proof:
        """What the server makes of the drafts in `directory`.

        Raises:
            InitError: A draft does not load, `lint` finds an error in one, or the key would
                reach anything but the lights that were surveyed.
        """
        settings = self.settings.model_copy(
            update={
                "policy_file": directory / POLICY_FILE,
                "clients_file": directory / CLIENTS_FILE,
                "household_file": directory / HOUSEHOLD_FILE,
                "data_dir": directory,
                "persona_file": None,
                "quirks_file": None,
            }
        )
        try:
            container = Container(settings, self.overrides)
            await container.clients.reload()
        except HasoError as error:
            told = str(error).replace(f"{directory}{os.sep}", "")  # gone when this is read
            raise InitError(f"no draft was written, because one does not load: {told}") from None
        clients = container.clients.everyone()
        reach = KeyAloneReach(container.explainer, self.ids).generate(
            clients, container.policy, self.snapshot
        )
        if {entry.entity_id for entry in reach} != {
            light.entity_id for light in survey.room.lights
        }:
            raise InitError(
                "no draft was written: its key would not reach the lights of the room and nothing "
                "else. This is a fault of haso-mcp: please report it"
            )
        report = LintReport.of(
            settings, clients, container.policy, container.household, container.house, self.snapshot
        )
        if report.errors:
            told = printable_line(report.errors[0])
            raise InitError(f"no draft was written, because lint refuses it: {told}")
        return _Proof(tuple(render_reach(reach).splitlines()), tuple(report.lines()))


# ------------------------------------------------------------------------------------ the report


def _next_steps(out: Path, survey: Survey) -> Iterator[str]:
    policy, clients = (shlex.quote(str(out.absolute() / name)) for name in _POINTED_AT)
    yield "read the three files, and switch on what you want by deleting its #"
    yield from filter(None, (in_the_way_told(survey), too_many_told(survey)))
    yield (
        f"run `haso-mcp keygen`, and put its sha256 line under `keys:` of {client_id(survey)}, in "
        "place of the [], as far in as the note there shows"
    )
    yield (
        f"set HASO_MCP_POLICY_FILE={policy}, HASO_MCP_CLIENTS_FILE={clients} and HASO_MCP_DATA_DIR "
        "to a directory that is there, for the server's own files"
    )
    yield f"set HASO_MCP_HOUSEHOLD_FILE too, once something in {HOUSEHOLD_FILE} is switched on"
    yield "run `haso-mcp lint` and `haso-mcp reach` after every edit"


def _as_text(out: Path, survey: Survey, proof: _Proof) -> str:
    room, area = survey.room, survey.room.area
    lines = [
        f'Three drafts in {out}, for one room: {shown(area.area_id)}, called "{shown(area.name)}"',
        "",
        f"What {client_id(survey)} would reach with its key alone, once it has one:",
        *(f"  {line}" for line in proof.reach),
    ]
    if room.only_switch:
        lines += ["", "Reached, and not known to dim: make sure that each is a lamp:"]
        lines += [
            f"  {called(light)}" for light in room.lights if light.entity_id in room.only_switch
        ]
    if odd := [(light, why) for light in room.lights if (why := not_meant(light))]:
        lines += ["", "Reached, and perhaps not meant by anybody who asks for the lights:"]
        lines += [f"  {called(light)}: {why}" for light, why in odd]
    if survey.kept_out:
        lines += ["", "Shown as lights, and kept from every client until you have seen them:"]
        lines += [f"  {called(kept.entity)}: {kept.why}" for kept in survey.kept_out]
    counts = Counter(candidate.kind for candidate in survey.candidates)
    found = ", ".join(f"{counts[kind]} {_IN_WORDS[kind]}" for kind in CandidateKind)
    lines += ["", f"Switched off, each with why it is or is not safe: {found}"]
    lines += ["", "What `haso-mcp lint` says of the drafts:", *(f"  {line}" for line in proof.lint)]
    others = [other for other in survey.rooms if other is not room]
    if others:
        lines += ["", f"Other rooms, with their lights, for --room: {rooms_told(others)}"]
    steps = enumerate(_next_steps(out, survey), 1)
    lines += ["", "Next:", *(f"  {number}. {step}" for number, step in steps)]
    return "".join(f"{line}\n" for line in lines)


def _as_json(out: Path, survey: Survey, proof: _Proof) -> str:
    room = survey.room
    odd = [_light_facts(light, why) for light in room.lights if (why := not_meant(light))]
    report: dict[str, JsonValue] = {
        "directory": str(out.absolute()),
        "files": [POLICY_FILE, CLIENTS_FILE, HOUSEHOLD_FILE],
        "client": client_id(survey),
        "room": _room_facts(room),
        "rooms": [_room_facts(other) for other in survey.rooms],
        "reach": list(proof.reach),
        "only_switch": sorted(room.only_switch),
        "not_meant": odd,
        "kept_out": [_light_facts(kept.entity, kept.why) for kept in survey.kept_out],
        "in_the_way": [light.entity_id for light in survey.in_the_way],
        "candidates": [
            {
                "kind": found.kind.value,
                "entity_id": found.entity.entity_id,
                "name": shown(found.entity.name),
                "safe": found.safe,
                "why": found.why,
            }
            for found in survey.candidates
        ],
        "lint": list(proof.lint),
        "next": list(_next_steps(out, survey)),
    }
    return json.dumps(report, indent=2) + "\n"


def _light_facts(light: Entity, why: str) -> dict[str, JsonValue]:
    return {"entity_id": light.entity_id, "name": shown(light.name), "why": why}


def _room_facts(room: Room) -> dict[str, JsonValue]:
    area = room.area
    return {"id": area.area_id, "name": shown(area.name), "lights": len(room.lights)}
