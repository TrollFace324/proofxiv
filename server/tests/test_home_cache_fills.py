"""Concurrent public-home requests keep the original private, TTL and write boundaries."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from proofxiv_server.api.cache import MicroCache
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

HOME = "/api/v1/home"


class Page:
    """Hold only the first public response until the test finishes its writes."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.calls = 0
        self.fail = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        if request.method == "POST":
            await Response("write", 201)(scope, receive, send)
            return
        self.calls += 1
        seq = self.calls
        if seq == 1:
            self.started.set()
            await self.finish.wait()
        code = 503 if self.fail and seq == 1 else 200
        await Response(f"snapshot {seq}", code)(scope, receive, send)


@asynccontextmanager
async def client(ttl: float = 10.0) -> AsyncIterator[tuple[Page, MicroCache, httpx.AsyncClient]]:
    page = Page()
    cache = MicroCache(page, ttl=ttl)
    async with asyncio.timeout(4), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cache), base_url="https://proofxiv.test"
    ) as cli:
        try:
            yield page, cache, cli
        finally:
            page.finish.set()


async def test_public_home_is_filled_once_even_with_simultaneous_readers():
    async with client() as (page, cache, cli):
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        others = [asyncio.create_task(cli.get(HOME)) for _ in range(7)]
        await asyncio.sleep(0)
        page.finish.set()
        result = await asyncio.gather(first, *others)
        assert page.calls == 1
        assert [r.headers["x-cache"] for r in result] == ["miss", *(["hit"] * 7)]
        assert all(r.text == "snapshot 1" and r.status_code == 200 for r in result)
        assert not cache._home_fills
        assert cache.body_bytes == len(b"snapshot 1")


async def test_no_wait_for_session_credentials_query_fresh_or_other_page():
    async with client() as (page, _, cli):
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        for headers in [{"Authorization": "Bearer mock"}, {"Cookie": "pxv_session=demo"}]:
            response = await cli.get(HOME, headers=headers)
            assert response.status_code == 200
            assert "x-cache" not in response.headers
        for url in (HOME + "?view=new", "/api/v1/papers", "https://other.test" + HOME):
            response = await cli.get(url)
            assert response.headers["x-cache"] == "miss"
        response = await cli.get(HOME, headers={"Cache-Control": "no-cache"})
        assert response.headers["x-cache"] == "miss" and response.text == "snapshot 7"
        assert not first.done()
        page.finish.set()
        assert (await first).text == "snapshot 1"
        assert (await cli.get(HOME)).text == "snapshot 7"


async def test_write_releases_waiters_and_an_old_read_cannot_repopulate_the_cache():
    async with client() as (page, cache, cli):
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        second = asyncio.create_task(cli.get(HOME))
        await asyncio.sleep(0)
        assert (await cli.post("/api/v1/changes")).status_code == 201
        assert (await second).text == "snapshot 2"
        page.finish.set()
        assert (await first).text == "snapshot 1"
        third = await cli.get(HOME)
        assert third.text == "snapshot 2" and third.headers["x-cache"] == "hit"
        assert page.calls == 2 and not cache._home_fills


async def test_first_response_error_is_not_shared():
    async with client() as (page, cache, cli):
        page.fail = True
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        second = asyncio.create_task(cli.get(HOME))
        await asyncio.sleep(0)
        page.finish.set()
        assert (await first).status_code == 503
        assert (await second).text == "snapshot 2"
        assert (await cli.get(HOME)).headers["x-cache"] == "hit"
        assert not cache._home_fills


@pytest.mark.parametrize("cancel_owner", [True, False])
async def test_cancellation_releases_only_the_cancelled_request(cancel_owner: bool):
    async with client() as (page, cache, cli):
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        second = asyncio.create_task(cli.get(HOME))
        await asyncio.sleep(0)
        cancelled, remaining = (first, second) if cancel_owner else (second, first)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        page.finish.set()
        assert (await remaining).status_code == 200
        assert (await cli.get(HOME)).headers["x-cache"] == "hit"
        assert not cache._home_fills


async def test_stalled_fill_can_delay_a_reader_for_at_most_the_cache_window():
    async with client(ttl=0.1) as (page, cache, cli):
        first = asyncio.create_task(cli.get(HOME))
        await page.started.wait()
        assert (await cli.get(HOME)).text == "snapshot 2"
        assert not first.done()
        page.finish.set()
        assert (await first).status_code == 200
        assert not cache._home_fills
        await asyncio.sleep(0.13)
        assert (await cli.get(HOME)).text == "snapshot 3"
