"""Scopes: what a key may ask for at all, before any entity or tier is considered."""

from __future__ import annotations

from enum import StrEnum


class Scope(StrEnum):
    """A coarse permission attached to an API key in clients.yaml.

    A scope opens a group of tools; it never opens an entity. Which entities a client may touch is
    decided by the policy engine from the client's area scopes, per request.
    """

    HOUSE_ACT = "house:act"
    """Actuation tools on the voice mount: `handle_utterance`, `act`, `run_routine`."""

    HOUSE_READ = "house:read"
    """Read tools on the voice mount: `find`, `query`, and the context resources."""

    NODE_SELF = "node:self"
    """A node's own housekeeping: `node_hello`, `outbox_ack` and its outbox resource."""

    OPERATOR_READ = "operator:read"
    """Every tool of the read-only operator mount."""

    HOOKS_ANNOUNCE = "hooks:announce"
    """The plain HTTP announce hook, used by automation-kind keys."""
