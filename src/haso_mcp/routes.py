"""The plain HTTP routes beside the MCP mounts: liveness and metrics. Neither takes a key."""

from __future__ import annotations

from collections.abc import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
"""The text exposition format every Prometheus scraper reads."""


def build_routes(*, metrics_page: Callable[[], bytes]) -> list[Route]:
    """Build the two plain routes for the ASGI composition to mount beside the MCP servers.

    `metrics_page` renders the Prometheus text page, so this module imports no metrics library.
    """

    async def healthz(_request: Request) -> Response:
        # Liveness only: no dependency is asked, so it answers while Home Assistant is down, and it
        # tells an unauthenticated caller nothing but that the process runs.
        return JSONResponse({"status": "ok"})

    async def metrics(_request: Request) -> Response:
        return Response(metrics_page(), media_type=PROMETHEUS_CONTENT_TYPE)

    return [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/metrics", metrics, methods=["GET"]),
    ]
