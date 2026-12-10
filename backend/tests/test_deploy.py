"""CORS lockdown, /health, and the demo export. In memory, no network."""

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import install_cors
from app.services.demo import export_trip, make_card


def test_origin_list_parsing():
    s = Settings(cors_origins=" https://a.vercel.app/ ,https://b.dev,, ")
    assert s.cors_origin_list == ["https://a.vercel.app", "https://b.dev"]
    assert Settings(cors_origins="").cors_origin_list == []


def test_origin_pasted_as_markdown_link():
    link = "[https://a.vercel.app](https://a.vercel.app)"
    assert Settings(cors_origins=link).cors_origin_list == ["https://a.vercel.app"]


def test_wildcard_origin_is_refused():
    with pytest.raises(ValueError):
        install_cors(FastAPI(), ["*"])


async def _preflight(origin: str):
    api = FastAPI()
    install_cors(api, ["https://waypoint.vercel.app"])

    @api.get("/x")
    async def x():
        return {}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://test"
    ) as c:
        return await c.options(
            "/x",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )


def test_only_the_frontend_origin_gets_cors_headers(run_async):
    ok = run_async(_preflight("https://waypoint.vercel.app"))
    assert ok.headers["access-control-allow-origin"] == "https://waypoint.vercel.app"
    bad = run_async(_preflight("https://evil.example"))
    assert "access-control-allow-origin" not in bad.headers


def test_no_cors_when_unset(run_async):
    api = FastAPI()
    install_cors(api, [])

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as c:
            return await c.options(
                "/x", headers={"Origin": "https://a.b", "Access-Control-Request-Method": "GET"}
            )

    assert "access-control-allow-origin" not in run_async(go()).headers


def test_demo_export_is_public_and_card_matches(trip):
    request, result = trip
    data = export_trip(request, result)
    assert "attempts" not in data["result"] and "geoapify_credits" not in data["result"]
    assert "free_text" not in data["request"]
    card = make_card("jaipur", "Jaipur in 3 days", request, result)
    assert card.days == len(result["days"])
    assert card.stops == sum(len(d["stops"]) for d in result["days"])
    assert card.slug == "jaipur"


def test_vercel_deployment_urls_match_the_regex(run_async):
    pattern = r"^https://waypoint(-[a-z0-9]+)*-shriyansh212\.vercel\.app$"

    async def go(origin: str):
        api = FastAPI()
        install_cors(api, [], pattern)

        @api.get("/x")
        async def x():
            return {}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as c:
            return await c.options(
                "/x", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}
            )

    good = "https://waypoint-kll64nerg-shriyansh212.vercel.app"
    assert run_async(go(good)).headers["access-control-allow-origin"] == good
    for bad in ("https://waypoint-x-other.vercel.app", "https://evil.example"):
        assert "access-control-allow-origin" not in run_async(go(bad)).headers


def test_match_everything_regex_is_refused():
    with pytest.raises(ValueError):
        install_cors(FastAPI(), [], ".*")


def test_the_browser_may_patch_edits_from_the_frontend_origin(run_async):
    """Editing a plan is a PATCH; without it in the allowed methods the browser blocks the call
    from the Vercel site to the API (a same-origin dev proxy never shows the problem)."""

    async def go():
        api = FastAPI()
        install_cors(api, ["https://waypoint.vercel.app"])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as c:
            return await c.options(
                "/api/trips/t/items",
                headers={
                    "Origin": "https://waypoint.vercel.app",
                    "Access-Control-Request-Method": "PATCH",
                },
            )

    response = run_async(go())
    assert response.status_code == 200
    assert "PATCH" in response.headers["access-control-allow-methods"]


def test_the_session_cookie_may_cross_from_the_frontend_origin_and_no_other(run_async):
    """Credentials are allowed only for the exact frontend origin, and the custom header that
    cookie-authenticated writes must carry (CSRF protection) is an allowed request header."""

    async def go(origin):
        api = FastAPI()
        install_cors(api, ["https://waypoint.vercel.app"])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://test"
        ) as c:
            return await c.options(
                "/api/trips",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "x-waypoint,content-type",
                },
            )

    ok = run_async(go("https://waypoint.vercel.app"))
    assert ok.headers["access-control-allow-credentials"] == "true"
    assert ok.headers["access-control-allow-origin"] == "https://waypoint.vercel.app"
    assert "x-waypoint" in ok.headers["access-control-allow-headers"].lower()
    bad = run_async(go("https://evil.example"))
    assert "access-control-allow-origin" not in bad.headers  # so the browser refuses the call
