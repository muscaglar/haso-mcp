"""Looking at audit files, and tampering with them, the way an operator or a full disk would.

Plain blocking calls, kept in one place and out of the async test bodies: a test shares its event
loop with nothing, so there is nobody to hold up.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
from pathlib import Path
from typing import cast

from haso_house.domain.audit import AuditRecord
from haso_house.domain.json_types import JsonValue
from tests.audit_log.records import numbers


def read(path: Path) -> bytes:
    """The bytes of one file."""
    return path.read_bytes()


def write(path: Path, *pieces: bytes) -> None:
    """Replace a file with `pieces`, one after the other."""
    path.write_bytes(b"".join(pieces))


def size(path: Path) -> int:
    """How many bytes a file holds."""
    return path.stat().st_size


def mode(path: Path) -> int:
    """The permission bits of a file."""
    return stat.S_IMODE(path.stat().st_mode)


def make_directory(path: Path) -> None:
    """Create a directory, for a log to live in or to stand in a log's way."""
    path.mkdir()


def make_empty_file(path: Path) -> None:
    """Create a file with nothing in it."""
    path.touch()


def is_directory(path: Path) -> bool:
    """Whether a directory is (still) there."""
    return path.is_dir()


def exists(path: Path) -> bool:
    """Whether anything is there."""
    return path.exists()


def audit_files(log_path: Path) -> list[str]:
    """The names of the current file and everything beside it that starts the same way, sorted."""
    return sorted(path.name for path in log_path.parent.glob(f"{log_path.stem}*"))


def bytes_on_disk(log_path: Path) -> int:
    """What the current file and its neighbours take up together."""
    return sum(path.stat().st_size for path in log_path.parent.glob(f"{log_path.stem}*"))


def lines_of(path: Path) -> list[dict[str, JsonValue]]:
    """Every line of one audit file as a JSON object. Fails on a line that is not a whole one."""
    raw = path.read_bytes()
    assert raw.endswith(b"\n"), "the file ends in the middle of a line"
    return [cast("dict[str, JsonValue]", json.loads(line)) for line in raw.splitlines()]


def numbers_in(path: Path) -> list[int]:
    """The numbers of the `numbered` records in one audit file, in file order."""
    return numbers(AuditRecord.from_wire(line) for line in lines_of(path))


def lock_file(log_path: Path) -> Path:
    """The file every user of one audit log locks: part of what the log leaves on a disk."""
    return log_path.with_name(f".{log_path.name}.lock")


def is_locked(log_path: Path) -> bool:
    """Whether somebody holds the lock on the audit files right now. Asks without waiting."""
    descriptor = os.open(lock_file(log_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False
