"""The type-ahead proxy: the key stays on the server and failures become clean errors."""

import httpx

from app.api import places as places_api
from app.main import app
from app.models.geo import Suggestion
from app.tools import MissingApiKeyError, ProviderError


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def get(run_async, settings, path, fake):
    app.state.settings = settings
    original = places_api.autocomplete
    places_api.autocomplete = fake
    try:

        async def go():
            async with client() as http:
                return await http.get(path)

        return run_async(go())
    finally:
        places_api.autocomplete = original


def test_cities_returns_suggestions_and_never_the_key(run_async, settings):
    seen = {}

    async def fake(text, **kwargs):
        seen.update(text=text, **{k: v for k, v in kwargs.items() if k != "settings"})
        return [Suggestion(title="Jaipur", subtitle="India", lat=26.9, lon=75.8)]

    response = get(run_async, settings, "/api/places/cities?q=%20jai", fake)

    assert response.status_code == 200
    assert response.json() == [{"title": "Jaipur", "subtitle": "India", "lat": 26.9, "lon": 75.8}]
    assert seen == {"text": "jai", "cities_only": True, "limit": 6}
    assert "test-key" not in response.text


def test_search_passes_the_city_centre(run_async, settings):
    seen = {}

    async def fake(text, **kwargs):
        seen.update(kwargs)
        return []

    response = get(run_async, settings, "/api/places/search?q=palace&lat=26.9&lon=75.8", fake)

    assert response.status_code == 200 and response.json() == []
    assert seen["near"] == (26.9, 75.8)


def test_bad_input_is_rejected(run_async, settings):
    async def fake(text, **kwargs):
        raise AssertionError("must not be called")

    assert get(run_async, settings, "/api/places/cities?q=a", fake).status_code == 422
    assert (
        get(run_async, settings, "/api/places/search?q=abc&lat=95&lon=0", fake).status_code == 422
    )
    assert get(run_async, settings, "/api/places/search?q=abc", fake).status_code == 422


def test_provider_failures_become_clean_errors(run_async, settings):
    async def down(text, **kwargs):
        raise ProviderError("geoapify autocomplete: HTTP 500", 500)

    async def no_key(text, **kwargs):
        raise MissingApiKeyError("GEOAPIFY_KEY is not set")

    bad = get(run_async, settings, "/api/places/cities?q=jaipur", down)
    missing = get(run_async, settings, "/api/places/cities?q=jaipur", no_key)

    assert bad.status_code == 502 and "HTTP 500" not in bad.text
    assert missing.status_code == 503 and "GEOAPIFY_KEY" not in missing.text
