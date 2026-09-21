"""uvicorn on a real loopback socket. Skipped by default: run with `--run-live`.

uvicorn only LOGS a lifespan that failed, so these are the tests that show `Container.run`
raising what went wrong itself; the socket-free tests show it against a double.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import socket
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx2
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from haso_house.house_model import HouseModel
from haso_house.ports import LogEvent
from haso_mcp.asgi import BackgroundServiceError, serve
from haso_mcp.config import ConfigError
from tests.app.harness import Elm

WAIT_S = 10.0
CONNECT_RETRIES = 6


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.mark.live
async def test_a_cancelled_serve_announces_the_exit_and_waits_for_the_shutdown() -> None:
    told: list[str] = []
    up = asyncio.Event()

    async def alive(_request: object) -> PlainTextResponse:
        return PlainTextResponse("ok")

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        up.set()
        yield
        told.append("app shut down")

    app = Starlette(routes=[Route("/alive", alive)], lifespan=lifespan)
    port = _free_port()
    serving = asyncio.ensure_future(
        serve(app, host="127.0.0.1", port=port, on_exit=lambda: told.append("exit began"))
    )
    await asyncio.wait_for(up.wait(), WAIT_S)
    # uvicorn starts the app BEFORE it listens, so the first connects may be refused: retry them.
    patient = httpx2.AsyncHTTPTransport(retries=CONNECT_RETRIES)
    async with httpx2.AsyncClient(
        transport=patient, base_url=f"http://127.0.0.1:{port}", timeout=WAIT_S
    ) as http:
        answer = await http.get("/alive")

    serving.cancel()
    await asyncio.wait_for(asyncio.gather(serving, return_exceptions=True), WAIT_S)

    assert answer.status_code == 200
    assert told[0] == "exit began"
    assert told[-1] == "app shut down", "serve returned only after the app's lifespan had ended"


@pytest.mark.live
@pytest.mark.parametrize("fault", ["a service crashes", "the clients cannot be loaded"])
async def test_under_real_uvicorn_run_raises_what_uvicorn_only_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    async def crash(_self: HouseModel) -> None:
        raise RuntimeError("a bug in the mirror")

    elm = Elm()
    if fault == "a service crashes":
        monkeypatch.setattr(HouseModel, "run", crash)
    else:
        elm.key_source.failing = True
    with_uvicorn = dataclasses.replace(elm.overrides(), serve=None)
    container = elm.container(tmp_path, with_uvicorn, bind_port=_free_port())

    with pytest.raises((BackgroundServiceError, ConfigError)) as ended:
        await asyncio.wait_for(container.run(), WAIT_S)

    crashed = isinstance(ended.value, BackgroundServiceError)
    assert crashed == (fault == "a service crashes")
    assert bool(elm.telemetry.events_named(LogEvent.SERVER_STOPPING)) == crashed
