"""PDF export (Phase 10.7): the layout's content, the static maps, and the per-version cache."""

import io
from datetime import UTC, datetime

import pypdf
from PIL import Image

from app.services.pdf import PdfService
from app.services.staticmap import Marker, render_map
from tests.api.test_trips_api import api, client, create_and_finish  # noqa: F401


def _png(color=(120, 160, 120), size=(256, 256)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (900, 600), (200, 80, 40)).save(out, format="JPEG")
    return out.getvalue()


class FakeFetch:
    """Tiles and photos from memory; counts calls and can fail on demand."""

    def __init__(self, fail=False):
        self.urls: list[str] = []
        self.fail = fail

    async def __call__(self, url: str):
        self.urls.append(url)
        if self.fail:
            return None
        return _png() if "tile.openstreetmap.org" in url else _jpeg()


def _text(pdf: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() for page in reader.pages)


def _pages(pdf: bytes) -> int:
    return len(pypdf.PdfReader(io.BytesIO(pdf)).pages)


def _add_photo(db, trip_id: str) -> str:
    result = db["trips"].docs[trip_id]["result"]
    place = result["places"][0]
    place["photo"] = {
        "url": "https://upload.wikimedia.org/x/800px-a.jpg",
        "original_url": "https://upload.wikimedia.org/x/a.jpg",
        "author": "Jane Photographer",
        "license": "CC BY-SA 4.0",
        "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "source_url": "https://commons.wikimedia.org/wiki/File:A.jpg",
        "source": "wikimedia_commons",
        "fetched_at": datetime.now(UTC),
    }
    return place["name"]


def test_pdf_has_cover_a_page_per_day_summary_and_credits(run_async, api):  # noqa: F811
    async def go():
        fetch = FakeFetch()
        api.state.pdf = PdfService(api.state.db, fetch)
        trip_id = await create_and_finish()
        photo_place = _add_photo(api.state.db, trip_id)
        async with client() as http:
            response = await http.get(f"/api/trips/{trip_id}/pdf")
        return response, photo_place, fetch

    response, photo_place, fetch = run_async(go())

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "attachment" in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")
    text = _text(response.content)
    assert "Jaipur" in text
    assert "DAY 1" in text and "DAY 2" in text  # one page each, two-day trip
    assert photo_place in text
    assert "Jane Photographer" in text and "CC BY-SA 4.0" in text  # the photo's credit
    assert "Constraints checked" in text
    assert "checks passed" in text
    assert "Data sources and photo credits" in text
    assert "OpenStreetMap" in text
    assert _pages(response.content) >= 5  # cover, 2 days, summary, credits
    assert any("tile.openstreetmap.org" in u for u in fetch.urls)
    assert any("upload.wikimedia.org" in u for u in fetch.urls)


def test_pdf_is_cached_per_plan_version(run_async, api):  # noqa: F811
    async def go():
        fetch = FakeFetch()
        api.state.pdf = PdfService(api.state.db, fetch)
        trip_id = await create_and_finish()
        async with client() as http:
            first = await http.get(f"/api/trips/{trip_id}/pdf")
            calls = len(fetch.urls)
            second = await http.get(f"/api/trips/{trip_id}/pdf")
            calls_after = len(fetch.urls)
            not_modified = await http.get(
                f"/api/trips/{trip_id}/pdf", headers={"If-None-Match": first.headers["etag"]}
            )
            # an edit bumps the plan rev: the stored PDF is for the old version
            api.state.db["trips"].docs[trip_id]["rev"] += 1
            third = await http.get(f"/api/trips/{trip_id}/pdf")
        return first, second, third, not_modified, calls, calls_after, len(fetch.urls)

    first, second, third, not_modified, calls, calls_after, calls_final = run_async(go())

    assert first.headers["x-pdf-cache"] == "miss" and calls > 0
    assert second.headers["x-pdf-cache"] == "hit"
    assert calls_after == calls  # no re-fetching, no re-rendering
    assert second.content == first.content
    assert not_modified.status_code == 304
    assert third.headers["x-pdf-cache"] == "miss" and calls_final > calls
    assert third.headers["etag"] != first.headers["etag"]


def test_pdf_still_renders_when_every_image_fails_to_load(run_async, api):  # noqa: F811
    async def go():
        api.state.pdf = PdfService(api.state.db, FakeFetch(fail=True))
        trip_id = await create_and_finish()
        _add_photo(api.state.db, trip_id)
        async with client() as http:
            return await http.get(f"/api/trips/{trip_id}/pdf")

    response = run_async(go())

    assert response.status_code == 200
    text = _text(response.content)
    assert "DAY 1" in text
    assert "Jane Photographer" not in text  # no photo shown, so no credit claimed for it


def test_pdf_unknown_unfinished_and_shared(run_async, api):  # noqa: F811
    async def go():
        api.state.pdf = PdfService(api.state.db, FakeFetch())
        trip_id = await create_and_finish()
        async with client() as http:
            missing = await http.get("/api/trips/0000000000000000/pdf")
            share_id = (await http.post(f"/api/trips/{trip_id}/share")).json()["share_id"]
            shared = await http.get(f"/api/shared/{share_id}/pdf")
            await http.delete(f"/api/trips/{trip_id}/share")
            revoked = await http.get(f"/api/shared/{share_id}/pdf")
            api.state.db["trips"].docs[trip_id]["status"] = "running"
            running = await http.get(f"/api/trips/{trip_id}/pdf")
        return missing, shared, revoked, running

    missing, shared, revoked, running = run_async(go())

    assert missing.status_code == 404
    assert shared.status_code == 200 and shared.content.startswith(b"%PDF")
    assert revoked.status_code == 404
    assert running.status_code == 409


def test_static_map_is_a_png_with_markers_even_with_no_tiles(run_async):
    async def go(fetch):
        markers = [
            Marker(26.92, 75.82, "H", "hotel"),
            Marker(26.93, 75.83, "1"),
            Marker(26.95, 75.85, "2"),
        ]
        route = [(26.92, 75.82), (26.93, 75.83), (26.95, 75.85)]
        return await render_map(markers, route, fetch=fetch, width=400, height=200)

    with_tiles = run_async(go(FakeFetch()))
    blank = run_async(go(FakeFetch(fail=True)))

    for data in (with_tiles, blank):
        image = Image.open(io.BytesIO(data))
        assert image.size == (400, 200) and image.format == "PNG"
    assert with_tiles != blank  # the tile background is actually used
    # the route colour is drawn somewhere on the blank map
    assert any(px == (37, 99, 235) for px in Image.open(io.BytesIO(blank)).getdata())
