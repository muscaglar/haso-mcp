"""`/healthz` is liveness and nothing else; `/metrics` is the rendered page and nothing else."""

from __future__ import annotations

from typing import Any, NoReturn

import httpx2
from starlette.applications import Starlette
from starlette.routing import Route

from haso_mcp.routes import PROMETHEUS_CONTENT_TYPE, build_routes
from tests.routes_config.hook_harness import BASE_URL, HOOK, METRICS_PAGE, HookHarness


class _Untouchable:
    """A collaborator that fails the test the moment anything is asked of it."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"liveness asked a dependency for {name!r}")


def _no_metrics() -> bytes:
    raise AssertionError("liveness rendered the metrics page")


async def test_healthz_answers_ok_and_reveals_nothing_else(harness: HookHarness) -> None:
    async with harness.http() as http:
        response = await http.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert set(response.headers) == {"content-type", "content-length"}
    assert harness.telemetry.events == []
    assert harness.ids.minted == []


async def test_healthz_answers_with_no_dependency_at_all() -> None:
    nothing: Any = _Untouchable()
    app = Starlette(
        routes=build_routes(
            announce=nothing,
            clients=nothing,
            guard=nothing,
            metrics_page=_no_metrics,
            clock=nothing,
            ids=nothing,
            telemetry=nothing,
        )
    )

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE_URL
    ) as http:
        response = await http.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_healthz_is_the_same_for_a_caller_with_a_bad_key(harness: HookHarness) -> None:
    async with harness.http() as http:
        response = await http.get("/healthz", headers={"Authorization": "Bearer not-a-key"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_metrics_serves_exactly_the_rendered_page_as_prometheus_text(
    harness: HookHarness,
) -> None:
    async with harness.http() as http:
        response = await http.get("/metrics")

    assert response.status_code == 200
    assert response.content == METRICS_PAGE
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert response.headers["content-type"] == PROMETHEUS_CONTENT_TYPE


async def test_metrics_renders_a_fresh_page_for_every_scrape(harness: HookHarness) -> None:
    async with harness.http() as http:
        await http.get("/metrics")
        await http.get("/metrics")

    assert len(harness.scrapes) == 2


async def test_each_route_answers_its_own_method_only(harness: HookHarness) -> None:
    async with harness.http() as http:
        posted_to_health = await http.post("/healthz")
        posted_to_metrics = await http.post("/metrics")
        got_the_hook = await http.get(HOOK)

    assert posted_to_health.status_code == 405
    assert posted_to_metrics.status_code == 405
    assert got_the_hook.status_code == 405
    assert harness.announce.calls == []


def test_the_three_documented_paths_are_what_is_built(harness: HookHarness) -> None:
    routes = build_routes(
        announce=harness.announce,
        clients=harness.directory,
        guard=harness.guard,
        metrics_page=_no_metrics,
        clock=harness.clock,
        ids=harness.ids,
        telemetry=harness.telemetry,
    )

    assert all(isinstance(route, Route) for route in routes)
    assert [route.path for route in routes] == ["/healthz", "/metrics", "/hooks/announce"]
