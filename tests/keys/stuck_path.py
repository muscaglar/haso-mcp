"""A clients.yaml on a file system that a test can make stop answering, as a wedged mount does."""

from __future__ import annotations

import os
import threading
from pathlib import Path


class StuckPath(Path):
    """A path whose `stat` blocks while `answering` is clear, and counts how often it was asked."""

    answering: threading.Event
    entered: threading.Event
    stats: int

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        self.stats += 1
        self.entered.set()
        self.answering.wait(timeout=30)  # a failing test must still come to an end
        return super().stat(follow_symlinks=follow_symlinks)


def stuck_path(path: Path) -> StuckPath:
    """Wrap `path`; it answers until a test clears `answering`."""
    stuck = StuckPath(path)
    stuck.answering, stuck.entered, stuck.stats = threading.Event(), threading.Event(), 0
    stuck.answering.set()
    return stuck
