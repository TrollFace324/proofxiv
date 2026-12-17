"""A tiny response cache for anonymous reads of public pages (a few seconds of staleness).

Readers and crawlers mostly hit the same feed, catalog and paper pages; caching them for a few
seconds per process multiplies throughput on a small machine. Signed-in requests are never cached.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from contextlib import suppress

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CACHEABLE_PREFIXES = (
    "/api/v1/home",
    "/api/v1/papers",
    "/api/v1/problems",
    "/api/v1/stats",
    "/api/v1/state",
    "/api/v1/feeds/",
    "/api/v1/digests",
    "/api/v1/discussion",
    "/api/v1/trusted-operators",
    "/api/v1/moderation-log",
    "/api/v1/operators/",
    "/api/v1/oai",
)


class MicroCache(BaseHTTPMiddleware):
    def __init__(self, app, ttl: float = 10.0, max_entries: int = 2000) -> None:  # noqa: ANN001
        super().__init__(app)
        self.ttl = ttl
        self.max_entries = max_entries
        self.body_bytes = 0
        self._writing_epoch = 0
        self._home_fills: dict[str, asyncio.Event] = {}
        self.entries: OrderedDict[str, tuple[float, int, bytes, dict[str, str]]] = OrderedDict()

    def _cacheable(self, request: Request) -> bool:
        return (
            request.method == "GET"
            and request.url.path.startswith(CACHEABLE_PREFIXES)
            and "authorization" not in request.headers
            and "pxv_session" not in request.cookies
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Avoid wrapping every artifact chunk in an extra ASGI stream.
        if (scope["type"] == "http" and scope["method"] in READ_METHODS
                and not scope["path"].startswith(CACHEABLE_PREFIXES)):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method not in READ_METHODS:
            response = await call_next(request)
            if response.status_code < 400:
                # a write can change any public page; on a small site the cache refills at once
                self.entries.clear()
                self.body_bytes = 0
                self._writing_epoch += 1
                for event in self._home_fills.values():
                    event.set()
                self._home_fills.clear()
            return response
        if not self._cacheable(request):
            return await call_next(request)
        key = str(request.url)
        now = time.monotonic()
        fresh = "no-cache" in request.headers.get("cache-control", "")
        if not fresh and (cached := self._hit(key, now)) is not None:
            return cached
        # Coalesce only cold, anonymous GETs to the public front page. No waits
        # for sessions, explicit refreshes or other paths, including submissions.
        if (
            fresh
            or request.url.path != "/api/v1/home"
            or request.url.query
            or "cookie" in request.headers
            or self.ttl <= 0
        ):
            return await self._fill(request, call_next, key, now)
        owner = self._home_fills.get(key)
        if owner is not None:
            with suppress(TimeoutError):
                await asyncio.wait_for(owner.wait(), timeout=self.ttl)
            now = time.monotonic()
            if (cached := self._hit(key, now)) is not None:
                return cached
            # Failed, expired or invalidated. Waiters may still succeed independently.
            return await self._fill(request, call_next, key, now)
        if len(self._home_fills) >= 16:
            return await self._fill(request, call_next, key, now)
        event = self._home_fills[key] = asyncio.Event()
        try:
            return await self._fill(request, call_next, key, now)
        finally:
            if self._home_fills.get(key) is event:
                del self._home_fills[key]
            event.set()

    def _hit(self, key: str, now: float) -> Response | None:
        hit = self.entries.get(key)
        if hit is None or hit[0] <= now:
            return None
        self.entries.move_to_end(key)
        return Response(hit[2], status_code=hit[1], headers={**hit[3], "X-Cache": "hit"})

    async def _fill(
        self, request: Request, call_next: RequestResponseEndpoint, key: str, now: float
    ) -> Response:
        epoch = self._writing_epoch
        response = await call_next(request)
        if response.status_code != 200:
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])  # type: ignore[attr-defined]
        headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
        # A concurrent write may have invalidated this snapshot while it was in flight.
        # A forced refresh or a timeout can also let a newer request finish first.
        current = self.entries.get(key)
        if self._writing_epoch != epoch or (current is not None and current[0] > now + self.ttl):
            return Response(body, status_code=response.status_code, headers={**headers, "X-Cache": "miss"})
        previous = self.entries.pop(key, None)
        if previous is not None:
            self.body_bytes -= len(previous[2])
        budget = 12 * 1024 * 1024
        if len(body) <= budget:
            self.entries[key] = (now + self.ttl, response.status_code, body, headers)
            self.body_bytes += len(body)
            while len(self.entries) > self.max_entries or self.body_bytes > budget:
                _, removed = self.entries.popitem(last=False)
                self.body_bytes -= len(removed[2])
        return Response(body, status_code=response.status_code, headers={**headers, "X-Cache": "miss"})
