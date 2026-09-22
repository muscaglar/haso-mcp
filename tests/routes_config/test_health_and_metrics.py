"""`/healthz` is liveness and nothing else; `/metrics` is the rendered page and nothing else."""

from __future__ import annotations

import httpx2
from starlette.applications import Starlette

from haso_mcp.routes import PROMETHEUS_CONTENT_TYPE, build_routes

BASE_URL = "http://127.0.0.1:8765"
METRICS_PAGE = b"# HELP haso_build_info The running build.\nhaso_build_info 1\n"


def _no_metrics() -> bytes:
    raise AssertionError("liveness rendered the metrics page")


def _http(scrapes: list[None] | None = None) -> httpx2.AsyncClient:
    """The plain routes alone, with a metrics page that counts how often it was rendered."""

    def page() -> bytes:
        (scrapes if scrapes is not None else []).append(None)
        return METRICS_PAGE

    app = Starlette(routes=build_routes(metrics_page=page))
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL)


async def test_healthz_answers_ok_with_no_dependency_and_reveals_nothing_else() -> None:
    app = Starlette(routes=build_routes(metrics_page=_no_metrics))
    transport = httpx2.ASGITransport(app=app)

    async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as http:
        response = await http.get("/healthz", headers={"Authorization": "Bearer not-a-key"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert set(response.headers) == {"content-type", "content-length"}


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


async def test_each_route_answers_its_own_method_only_and_the_hook_is_gone() -> None:
    async with _http() as http:
        answers = [
            await http.post("/healthz"),
            await http.post("/metrics"),
            await http.post("/hooks/announce", json={"target": "kitchen-node", "text": "Hello."}),
        ]

    assert [answer.status_code for answer in answers] == [405, 405, 404]
    assert [route.path for route in build_routes(metrics_page=_no_metrics)] == [
        "/healthz",
        "/metrics",
    ]
