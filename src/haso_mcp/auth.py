"""Static bearer keys for the SDK's authentication, and which tools a client gets to see.

The SDK asks a `TokenVerifier` what a presented bearer token is worth. Here the token is one of
this server's own API keys, and the answer comes from the `ClientDirectory`, which hashes the key
and compares it in constant time with every stored hash. The principal is the client id.

Two HTTP answers follow from what the verifier returns. No usable key means no token, which the
SDK answers 401. A usable key on a mount that does not serve its client gets a token WITHOUT that
mount's scope, which the SDK (told to require it) answers 403. Every 401 and 403 is classified,
logged and audited in one place, the gate, so nothing is logged here.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from mcp.server.auth.provider import AccessToken

from haso_house.domain.clients import Client
from haso_house.domain.entry_points import EntryPointSpec, Mount, serves, tools_of
from haso_house.domain.scopes import Scope
from haso_house.ports.client_state import ClientDirectory

MOUNT_SCOPE: Mapping[Mount, str] = MappingProxyType(
    {mount: f"mount:{mount.value}" for mount in Mount}
)
"""The scope a token must carry to be let onto a mount at all.

A server passes `MOUNT_SCOPE[mount]` to the SDK as its one required scope. It is not a scope of
clients.yaml and no key can be configured to hold it: only `StaticKeyVerifier` grants it.
"""

WITHHELD_KEY = "static-key-withheld"
"""What an `AccessToken` carries in place of the presented key.

The SDK keeps the token object in the request context, where a handler, a `repr` or a debugger
can reach it. Nothing needs the key after verification, so it stops here.
"""


class StaticKeyVerifier:
    """The SDK's `TokenVerifier` for one mount, over this server's own client keys."""

    def __init__(self, clients: ClientDirectory, mount: Mount) -> None:
        self._clients = clients
        self._mount = mount

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the access token of the key's client, or None for an unknown or expired key.

        The token's scopes are the client's own, plus the mount's scope when this mount serves
        the client's kind and the client is not suspended. A suspended client holds no scope.
        """
        client = self._clients.authenticate(token).principal
        if client is None:
            return None
        scopes = [scope.value for scope in Scope if client.has_scope(scope)]
        if serves(self._mount, client.kind) and not client.suspended:
            scopes.append(MOUNT_SCOPE[self._mount])
        return AccessToken(token=WITHHELD_KEY, client_id=client.client_id, scopes=scopes)


def visible_tools(client: Client, mount: Mount) -> tuple[EntryPointSpec, ...]:
    """Return the tools of `mount` this client may see and call, in catalogue order.

    Default deny: a tool is visible only when the mount serves the client's kind and the client
    holds the tool's scope. Anything else is left out of the list and answered "unknown tool", so
    that its existence is not revealed. The use cases check scope again on every call.
    """
    if not serves(mount, client.kind):
        return ()
    return tuple(spec for spec in tools_of(mount) if client.has_scope(spec.scope))
