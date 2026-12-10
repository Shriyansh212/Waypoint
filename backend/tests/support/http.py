"""An in-memory API client that behaves like one browser: cookies set by a response are sent
with the next request (new `client()` objects share one jar, as one browser's tabs do)."""

import httpx

from app.main import app

JAR = httpx.Cookies()


def _remember(client: httpx.AsyncClient):
    async def keep(response: httpx.Response) -> None:
        JAR.update(client.cookies)  # what the server just set, merged into the browser's jar

    return keep


def client(*, fresh: bool = False, header: bool = True) -> httpx.AsyncClient:
    """`fresh`: a different browser (no cookies, its own jar). `header`: send X-Waypoint, as the
    pages do; False to check what the server does without it."""
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Waypoint": "1"} if header else {},
    )
    if not fresh:
        for cookie in JAR.jar:
            http.cookies.jar.set_cookie(cookie)
        http.event_hooks["response"] = [_remember(http)]
    return http
