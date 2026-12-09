"""Record real provider responses into tests/fixtures/.

Run from backend/:  uv run python -m scripts.record_fixtures

Keyless APIs (Open-Meteo, Wikidata, Commons) are always recorded. Geoapify and ORS are
recorded only when GEOAPIFY_KEY / ORS_KEY are set. API keys are scrubbed from the saved
bodies. This is the only code that talks to live APIs; the tests never do.
"""

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx

from app.config import get_settings
from app.models.geo import LatLon
from app.tools import climate, geocode, photo_for, place_details, search_places
from app.tools.ors import route_geometry, travel_matrix

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
PINNED_TODAY = date(2026, 12, 9)  # keeps the climate window (2016-2025) stable for tests
JAIPUR = (26.9124, 75.7873)


class RecordingTransport(httpx.AsyncHTTPTransport):
    """Saves each JSON response as <label>.<n>.json, then hands it on unchanged."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s]
        self.label = "unlabeled"
        self._counts: dict[str, int] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        body = (await response.aread()).decode("utf-8")
        for secret in self.secrets:
            body = body.replace(secret, "REDACTED")
        if response.is_success:
            n = self._counts[self.label] = self._counts.get(self.label, 0) + 1
            data = json.loads(body)
            path = OUT / f"{self.label}.{n}.json"
            indent = 1 if len(body) < 50_000 else None  # keep big payloads compact
            path.write_text(
                json.dumps(data, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            print(f"recorded {path.name}")
        return httpx.Response(
            response.status_code,
            content=body.encode("utf-8"),
            headers={"content-type": response.headers.get("content-type", "application/json")},
            request=request,
        )


async def main() -> None:
    settings = get_settings()
    OUT.mkdir(parents=True, exist_ok=True)
    transport = RecordingTransport(
        [settings.geoapify_key.get_secret_value(), settings.ors_key.get_secret_value()]
    )
    async with httpx.AsyncClient(
        transport=transport,
        timeout=60,
        headers={"User-Agent": settings.http_user_agent},
    ) as client:
        transport.label = "climate_jaipur"
        await climate(*JAIPUR, 1, today=PINNED_TODAY, client=client)

        transport.label = "photo_taj_mahal"
        await photo_for("Q9141", client=client)

        if settings.geoapify_key.get_secret_value():
            transport.label = "geocode_jaipur"
            found = await geocode("Jaipur", client=client)
            transport.label = "search_places_jaipur"
            places = await search_places(
                found.lat, found.lon, ["tourism.attraction"], 20, client=client
            )
            transport.label = "place_details_jaipur"
            await place_details(places[0].id, client=client)
            points = [LatLon(lat=p.lat, lon=p.lon) for p in places[:4]]
        else:
            print("skipped Geoapify: GEOAPIFY_KEY not set")
            points = []

        if settings.ors_key.get_secret_value() and len(points) >= 2:
            transport.label = "ors_matrix_foot"
            await travel_matrix(points, "foot-walking", client=client)
            transport.label = "ors_directions_foot"
            await route_geometry(points, "foot-walking", client=client)
        else:
            print("skipped ORS: ORS_KEY not set (or no Geoapify points to route through)")


if __name__ == "__main__":
    asyncio.run(main())
