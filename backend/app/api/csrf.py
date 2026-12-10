"""Cookie-authenticated writes must carry a custom header.

A page on another site can make a browser send our cookies with a plain form POST (no CORS
preflight), which is how cross-site request forgery works. A custom header cannot be set by a
form, and a script on another origin that sets one triggers a preflight that our CORS policy
refuses. So: an unsafe request that carries a Waypoint cookie must also carry `X-Waypoint`.
Requests with no cookie (token links, tests, curl) are not affected: there is nothing to forge.
Pure ASGI on purpose: the usual decorator-style middleware breaks disconnect detection for the
event streams.
"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE = {"GET", "HEAD", "OPTIONS"}
COOKIES = (b"wp_session=", b"wp_anon=")


class RequireCustomHeader:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in SAFE
            and scope["path"].startswith("/api/")
        ):
            headers = dict(scope["headers"])
            cookie = headers.get(b"cookie", b"")
            if any(name in cookie for name in COOKIES) and b"x-waypoint" not in headers:
                reply = JSONResponse({"detail": "Missing X-Waypoint header."}, status_code=403)
                await reply(scope, receive, send)
                return
        await self.app(scope, receive, send)
