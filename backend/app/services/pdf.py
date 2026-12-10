"""PDF export (Phase 10.7): a print layout of a finished trip, rendered on the server.

HTML (Jinja) -> PDF with xhtml2pdf, a pure-Python engine, so the image needs no browser and no
native libraries. Day maps are static OpenStreetMap images stitched by `staticmap`. Photos are
fetched once, shrunk and embedded with their credit.

The PDF is cached per plan version: the key is the trip's `rev` (bumped by every edit and undo)
plus `PDF_VERSION` (bumped when this template changes), so an edit makes the next download
re-render and anything else is a lookup.
"""

import asyncio
import base64
import io
import logging
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
from bson import Binary
from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image
from pymongo.asynchronous.database import AsyncDatabase
from xhtml2pdf import pisa

from app.data.currency import group_indian, round_estimate_inr
from app.graph.state import UserRequest
from app.models.place import HoursConfidence
from app.models.trip import TripResult
from app.planning.models import DayPlan
from app.services.staticmap import Fetcher, Marker, render_map

log = logging.getLogger(__name__)

PDFS = "pdfs"
PDF_VERSION = 2  # bump when the template or layout changes: cached PDFs then re-render
PHOTO_WIDTH = 360  # pixels kept per photo; shown at ~92pt wide
MAX_DOWNLOAD = 6_000_000  # bytes; a larger "photo" is not embedded

OSM_SOURCE = {
    "name": "OpenStreetMap",
    "url": "https://www.openstreetmap.org/copyright",
    "license": "Map tiles and data © OpenStreetMap contributors, ODbL",
}

_env = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent.parent / "templates"),
    autoescape=select_autoescape(["html"]),
)


class NotReady(Exception):
    """The trip has no finished plan to print."""


def http_fetcher(user_agent: str, timeout: float = 10.0) -> Fetcher:
    """A fetcher that identifies itself (OpenStreetMap's tile policy requires it) and returns
    None on any failure, so a missing image never fails the export."""
    client_box: dict[str, httpx.AsyncClient] = {}

    async def fetch(url: str) -> bytes | None:
        if not url.startswith("https://"):
            return None
        client = client_box.setdefault(
            "c",
            httpx.AsyncClient(
                headers={"User-Agent": user_agent}, timeout=timeout, follow_redirects=True
            ),
        )
        try:
            response = await client.get(url)
        except httpx.HTTPError:
            return None
        if response.status_code != 200 or len(response.content) > MAX_DOWNLOAD:
            return None
        return response.content

    return fetch


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _shrink(data: bytes) -> str | None:
    """A JPEG data URI no wider than PHOTO_WIDTH, or None if the bytes are not an image."""
    try:
        image = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None
    if image.width > PHOTO_WIDTH:
        image = image.resize((PHOTO_WIDTH, round(image.height * PHOTO_WIDTH / image.width)))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=80)
    return _data_uri(out.getvalue(), "image/jpeg")


def _hhmm(value: Any) -> str:
    return value.strftime("%H:%M")


def _long_date(value: date) -> str:
    return f"{value.strftime('%A')} {value.day} {value.strftime('%B %Y')}"


def _short_date(value: date) -> str:
    return f"{value.day} {value.strftime('%b %Y')}"


def _month_name(month: int) -> str:
    return date(2000, month, 1).strftime("%B")


class _Stays:
    """Hotels by id, across every leg of a multi-city trip."""

    def __init__(self, result: TripResult):
        self.by_id: dict[str, tuple[str, float, float]] = {}
        self.city_of: dict[str, str] = {}
        legs = result.legs or [result]
        for leg in legs:
            if leg.stay:
                hotel = leg.stay.hotel
                self.by_id[hotel.id] = (hotel.name or "Your hotel", leg.stay.lat, leg.stay.lon)
                self.city_of[hotel.id] = leg.city or ""

    def get(self, hotel_id: str) -> tuple[str, float, float] | None:
        return self.by_id.get(hotel_id)


def _title(result: TripResult) -> str:
    if result.legs:
        return " → ".join(leg.city or "?" for leg in result.legs)
    return result.city or "Your trip"


def _transfer_text(item: Any) -> str:
    return (
        f"{item.from_city} to {item.to_city} by {item.chosen_mode.value.replace('_', ' ')}, "
        f"leaving {_hhmm(item.depart)}, arriving {_hhmm(item.arrive)}."
    )


def _stay_blocks(result: TripResult) -> list[dict[str, Any]]:
    blocks = []
    for leg in result.legs or [result]:
        stay = leg.stay
        if stay is None:
            continue
        near = {
            "lodging": "Picked from lodging near the centre of the plan.",
            "centre_fallback": (
                "No lodging data was found, so the plan starts from the centre of town: "
                "pick a place to stay close to it."
            ),
        }[stay.source]
        blocks.append(
            {
                "city": leg.city if result.legs else "",
                "name": stay.hotel.name or "Your hotel",
                "address": next(
                    (a.address for a in stay.alternatives if a.name == stay.hotel.name), None
                ),
                "why": near,
                "alternatives": ", ".join(a.name for a in stay.alternatives[:4]),
                "links": [{"site": link.site, "url": link.url} for link in stay.links],
            }
        )
    return blocks


async def _day_map(
    day: DayPlan, positions: dict[str, tuple[float, float]], stays: _Stays, fetch: Fetcher
) -> str | None:
    markers: list[Marker] = []
    hotel = stays.get(day.hotel_id)
    if hotel:
        markers.append(Marker(hotel[1], hotel[2], "H", "hotel"))
    for n, stop in enumerate(day.stops, start=1):
        if stop.place_id in positions:
            lat, lon = positions[stop.place_id]
            markers.append(Marker(lat, lon, str(n)))
    if not markers:
        return None
    route = day.route.coordinates if day.route else ()
    return _data_uri(await render_map(markers, route, fetch=fetch), "image/png")


async def build_context(result: TripResult, request: Any, fetch: Fetcher) -> dict[str, Any]:
    """Everything the template shows, as plain values. Network happens only here."""
    places = {p.id: p for p in result.places}
    positions = {p.id: (p.lat, p.lon) for p in result.places}
    shortlist = {s.place_id: s for s in result.shortlist}
    texts = result.texts
    stays = _Stays(result)
    transfers_by_date: dict[date, list[str]] = {}
    for item in result.transfers:
        transfers_by_date.setdefault(item.date, []).append(_transfer_text(item))

    photo_ids = list(
        dict.fromkeys(
            s.place_id
            for d in result.days
            for s in d.stops
            if s.place_id in places and places[s.place_id].photo
        )
    )
    photo_bytes = await asyncio.gather(
        *(fetch(places[pid].photo.url) for pid in photo_ids)  # type: ignore[union-attr]
    )
    photos = {
        pid: uri
        for pid, data in zip(photo_ids, photo_bytes, strict=True)
        if data and (uri := _shrink(data))
    }

    all_markers = [
        Marker(*positions[s.place_id])
        for d in result.days
        for s in d.stops
        if s.place_id in positions
    ]
    all_markers += [Marker(h[1], h[2], "H", "hotel") for h in stays.by_id.values()]
    cover_map = (
        _data_uri(await render_map(all_markers, fetch=fetch, height=380), "image/png")
        if all_markers
        else None
    )
    day_maps = await asyncio.gather(*(_day_map(d, positions, stays, fetch) for d in result.days))

    days = []
    for number, (day, day_map) in enumerate(zip(result.days, day_maps, strict=True), start=1):
        hotel = stays.get(day.hotel_id)
        stops = []
        for n, stop in enumerate(day.stops, start=1):
            place = places.get(stop.place_id)
            entry = shortlist.get(stop.place_id)
            photo = place.photo if place else None
            stops.append(
                {
                    "number": n,
                    "name": place.name if place else (entry.name if entry else stop.place_id),
                    "start": _hhmm(stop.start),
                    "depart": _hhmm(stop.depart),
                    "duration": entry.duration_min
                    if entry
                    else _minutes_between(stop.start, stop.depart),
                    "travel": stop.travel_min_from_previous,
                    "must_do": bool(entry and entry.must_do),
                    "cost": group_indian(round_estimate_inr(entry.est_cost))
                    if entry and entry.est_cost
                    else "",
                    "address": place.address if place else None,
                    "hours_note": (
                        "opening hours unconfirmed"
                        if place and place.hours_confidence != HoursConfidence.VERIFIED
                        else ""
                    ),
                    "tip": texts.place_tips.get(stop.place_id) if texts else None,
                    "reason": entry.reason if entry else None,
                    "photo": photos.get(stop.place_id),
                    "credit": f"{photo.author}, {photo.license}" if photo else "",
                }
            )
        days.append(
            {
                "number": number,
                "date": _long_date(day.date),
                "city": stays.city_of.get(day.hotel_id, "") if result.legs else "",
                "intro": texts.day_intros.get(f"day:{day.date.isoformat()}") if texts else None,
                "transfers": transfers_by_date.get(day.date, []),
                "map": day_map,
                "hotel": hotel[0] if hotel else None,
                "hotel_depart": _hhmm(day.hotel_depart),
                "hotel_return": _hhmm(day.hotel_return),
                "travel_min": day.travel_min,
                "lunch": f"{_hhmm(day.lunch.start)}–{_hhmm(day.lunch.end)}" if day.lunch else None,
                "stops": stops,
            }
        )

    credited = [
        {
            "place": places[pid].name,
            "author": places[pid].photo.author,  # type: ignore[union-attr]
            "license": places[pid].photo.license,  # type: ignore[union-attr]
            "source": places[pid].photo.source_url,  # type: ignore[union-attr]
        }
        for pid in photo_ids
        if pid in photos
    ]
    names = {pid: p.name for pid, p in places.items()} | {
        s.place_id: s.name for s in result.shortlist
    }
    reasons = {
        "closed_all_days": "closed on every day of the trip",
        "no_room": "did not fit in the days available",
        "removed_by_user": "removed by you",
    }
    climate = result.climate
    sources = [s.model_dump() for s in result.sources]
    if not any("openstreetmap" in s["name"].lower() for s in sources):
        sources.append(OSM_SOURCE)

    first = result.days[0].date if result.days else request.start_date
    last = result.days[-1].date if result.days else request.end_date
    nights = (last - first).days if first and last else 0
    brief = result.brief
    return {
        "title": _title(result),
        "date_range": (f"{_short_date(first)} – {_short_date(last)}" if first and last else ""),
        "nights": nights,
        "travellers": request.travellers,
        "cover_map": cover_map,
        "summary": brief.summary if brief else "",
        "highlights": [h.text for h in brief.highlights] if brief else [],
        "interests": ", ".join(request.interests),
        "pace": request.pace.value.capitalize() if request.pace else "",
        "stop_count": sum(len(d.stops) for d in result.days),
        "cost": group_indian(round_estimate_inr(result.estimated_cost_usd))
        if result.estimated_cost_usd
        else "",
        "days": days,
        "stays": _stay_blocks(result),
        "climate": {
            "month": _month_name(climate.month),
            "max": round(climate.avg_max_c),
            "min": round(climate.avg_min_c),
            "rain": round(climate.avg_rain_mm),
            "rainy": round(climate.rainy_days),
            "best": ", ".join(_month_name(m) for m in climate.best_months),
        }
        if climate
        else None,
        "packing": texts.packing_list if texts else [],
        "checks": {
            "total": result.checks.total,
            "passed": result.checks.passed,
            "failed": result.checks.failed,
            "warnings": result.checks.warnings,
            "lines": [
                {"severity": v.severity.value, "message": v.message} for v in result.checks.items
            ],
        },
        "dropped": [
            f"{names.get(d.place_id, d.place_id)}: {reasons.get(d.reason.value, d.reason.value)}"
            for d in result.dropped
        ],
        "unmatched": ", ".join(result.unmatched_must_dos),
        "sources": sources,
        "photos": credited,
        "generated": datetime.now(UTC).strftime("%d %b %Y"),
    }


def _minutes_between(start: Any, end: Any) -> int:
    return (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)


def html_to_pdf(html: str) -> bytes:
    out = io.BytesIO()
    status = pisa.CreatePDF(html, dest=out, encoding="utf-8")
    if status.err:
        raise RuntimeError(f"PDF rendering failed with {status.err} error(s)")
    return out.getvalue()


def render_html(context: dict[str, Any]) -> str:
    return _env.get_template("trip_pdf.html").render(**context)


def fingerprint(doc: dict[str, Any]) -> str:
    """Names this plan version. Also the ETag, so a browser can skip the download."""
    return f"{PDF_VERSION}-{doc.get('rev', 0)}"


class PdfService:
    def __init__(self, db: AsyncDatabase, fetch: Fetcher):
        self._db = db
        self._fetch = fetch
        self._locks: dict[str, asyncio.Lock] = {}

    async def pdf_for(self, doc: dict[str, Any]) -> tuple[bytes, str, bool]:
        """(pdf bytes, fingerprint, served_from_cache) for a trip document."""
        if doc.get("status") != "complete" or not doc.get("result"):
            raise NotReady
        trip_id, key = doc["_id"], fingerprint(doc)
        cached = await self._db[PDFS].find_one({"_id": trip_id})
        if cached and cached.get("key") == key:
            return bytes(cached["pdf"]), key, True
        lock = self._locks.setdefault(trip_id, asyncio.Lock())
        try:
            async with lock:  # two downloads at once render once
                cached = await self._db[PDFS].find_one({"_id": trip_id})
                if cached and cached.get("key") == key:
                    return bytes(cached["pdf"]), key, True
                result = TripResult.model_validate(doc["result"])
                request = UserRequest.model_validate(doc["request"])
                context = await build_context(result, request, self._fetch)
                pdf = await asyncio.to_thread(lambda: html_to_pdf(render_html(context)))
                await self._db[PDFS].replace_one(
                    {"_id": trip_id},
                    {
                        "_id": trip_id,
                        "key": key,
                        "pdf": Binary(pdf),
                        "created_at": datetime.now(UTC),
                    },
                    upsert=True,
                )
                return pdf, key, False
        finally:
            if not lock.locked():
                self._locks.pop(trip_id, None)
