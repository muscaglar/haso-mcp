"""`/metrics` is the freshly rendered page, served as Prometheus text.

That `/healthz` answers `{"status": "ok"}` to anybody, with Home Assistant down too, goes through
the real server: tests/e2e/test_announce_and_outage.py.
"""

from __future__ import annotations

import httpx2
from starlette.applications import Starlette

from haso_mcp.routes import PROMETHEUS_CONTENT_TYPE, build_routes

BASE_URL = "http://127.0.0.1:8765"
METRICS_PAGE = b"# HELP haso_build_info The running build.\nhaso_build_info 1\n"


def _http(scrapes: list[None]) -> httpx2.AsyncClient:
    """The plain routes alone, with a metrics page that counts how often it was rendered."""

    def page() -> bytes:
        scrapes.append(None)
        return METRICS_PAGE

    app = Starlette(routes=build_routes(metrics_page=page))
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)


async def test_metrics_serves_a_freshly_rendered_page_as_prometheus_text() -> None:
    scrapes: list[None] = []

    async with _http(scrapes) as http:
        response = await http.get("/metrics")
        await http.get("/metrics")

    assert response.status_code == 200
    assert response.content == METRICS_PAGE
    assert response.headers["content-type"] == PROMETHEUS_CONTENT_TYPE
    assert PROMETHEUS_CONTENT_TYPE == "text/plain; version=0.0.4; charset=utf-8"
    assert len(scrapes) == 2
