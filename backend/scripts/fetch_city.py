"""Fetch candidate places for a city and print them as a table.

Run from backend/:
    uv run python -m scripts.fetch_city "Jaipur" --interests history,food,markets

Uses the real Mongo cache and the live APIs (Geoapify, Wikidata, Commons), so it needs
GEOAPIFY_KEY and a reachable MONGO_URL. A second run is served from the cache.
"""

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass

import httpx
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.data.interests import INTEREST_CATEGORIES
from app.models.place import HoursConfidence, Place
from app.services.candidates import CandidateSet, find_candidates
from app.services.photos import cached_place_photo, has_photo_reference
from app.store.mongo import create_client
from app.tools import MissingApiKeyError, ToolError
from app.tools._http import TIMEOUT

PHOTO_CONCURRENCY = 5


@dataclass(frozen=True)
class Row:
    name: str
    category: str
    hours: str
    coords: str
    photo: str  # "yes" | "no" | "?" (lookup failed) | "-" (skipped)


def select_candidates(result: CandidateSet, limit: int) -> list[tuple[Place, str]]:
    """Up to `limit` places, taking one from each interest in turn so none dominates."""
    by_id = {place.id: place for place in result.places}
    queues = {interest: list(ids) for interest, ids in result.by_interest.items()}
    chosen: list[tuple[Place, str]] = []
    seen: set[str] = set()
    while len(chosen) < limit and any(queues.values()):
        for interest, queue in queues.items():
            while queue and queue[0] in seen:
                queue.pop(0)
            if queue and len(chosen) < limit:
                place_id = queue.pop(0)
                seen.add(place_id)
                chosen.append((by_id[place_id], interest))
    return chosen


def most_specific_category(categories: list[str]) -> str:
    return max(categories, key=lambda c: c.count(".")) if categories else "-"


def hours_cell(place: Place) -> str:
    if place.hours_confidence is HoursConfidence.VERIFIED and place.opening_hours_raw:
        return place.opening_hours_raw
    return "unverified"


def make_row(place: Place, photo: str) -> Row:
    return Row(
        name=place.name,
        category=most_specific_category(place.categories),
        hours=hours_cell(place),
        coords=f"{place.lat:.5f}, {place.lon:.5f}",
        photo=photo,
    )


def _fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 2] + ".."


def format_table(rows: list[Row]) -> str:
    columns = [
        ("#", 3, lambda i, r: str(i)),
        ("Name", 32, lambda i, r: r.name),
        ("Category", 34, lambda i, r: r.category),
        ("Hours", 30, lambda i, r: r.hours),
        ("Coordinates", 19, lambda i, r: r.coords),
        ("Photo", 5, lambda i, r: r.photo),
    ]
    header = "  ".join(title.ljust(width) for title, width, _ in columns)
    lines = [header, "  ".join("-" * width for _, width, _ in columns)]
    for index, row in enumerate(rows, start=1):
        lines.append(
            "  ".join(_fit(get(index, row), width).ljust(width) for _, width, get in columns)
        )
    return "\n".join(lines)


async def photo_flags(places: list[Place], db, http: httpx.AsyncClient, settings) -> list[str]:
    semaphore = asyncio.Semaphore(PHOTO_CONCURRENCY)

    async def one(place: Place) -> str:
        if not has_photo_reference(place):
            return "no"
        async with semaphore:
            try:
                photo = await cached_place_photo(place, db=db, client=http, settings=settings)
            except ToolError:
                return "?"
        return "yes" if photo else "no"

    return list(await asyncio.gather(*(one(p) for p in places)))


async def run(city: str, interests: list[str], limit: int, per_category: int, photos: bool) -> int:
    settings = get_settings()
    mongo = create_client(settings)
    db = mongo[settings.mongo_db]
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT, headers={"User-Agent": settings.http_user_agent}
        ) as http:
            result = await find_candidates(
                city,
                interests,
                db=db,
                client=http,
                settings=settings,
                per_category_limit=per_category,
            )
            chosen = select_candidates(result, limit)
            places = [place for place, _ in chosen]
            flags = await photo_flags(places, db, http, settings) if photos else ["-"] * len(places)
    except MissingApiKeyError as exc:
        print(f"error: {exc} (set it in backend/.env)", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except PyMongoError:
        print(
            "error: cannot reach MongoDB (is MONGO_URL correct and the server running?)",
            file=sys.stderr,
        )
        return 1
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await mongo.close()

    rows = [make_row(place, flag) for place, flag in zip(places, flags, strict=True)]
    verified = sum(place.hours_confidence is HoursConfidence.VERIFIED for place in places)
    cache_summary = ", ".join(f"{c}={s}" for c, s in result.category_cache.items())

    print(f"{result.city.name}  ({result.city.lat:.4f}, {result.city.lon:.4f})")
    print(f"cache: city={result.city_cache}; {cache_summary}")
    print()
    print(format_table(rows))
    print()
    found = sum(flag == "yes" for flag in flags)
    referenced = sum(has_photo_reference(place) for place in places)
    print(f"{len(rows)} candidates | hours verified: {verified} | photos found: {found}")
    print(f"places with any Wikimedia reference in OSM (the ceiling for photos): {referenced}")
    credits = result.credits
    print(f"Geoapify credits this run (estimated): {credits.total} {credits.by_endpoint()}")
    return 0


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s", stream=sys.stderr)
    # httpx logs every request URL at INFO, and Geoapify keeps its API key in the URL.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.fetch_city", description=__doc__)
    parser.add_argument("city")
    parser.add_argument(
        "--interests",
        required=True,
        help=f"comma-separated, from: {', '.join(sorted(INTEREST_CATEGORIES))}",
    )
    parser.add_argument("--limit", type=int, default=40, help="candidates to print (default 40)")
    parser.add_argument(
        "--per-category", type=int, default=20, help="places requested per Geoapify category"
    )
    parser.add_argument("--no-photos", action="store_true", help="skip Wikidata/Commons lookups")
    args = parser.parse_args(argv)
    interests = [i.strip().lower() for i in args.interests.split(",") if i.strip()]

    sys.stdout.reconfigure(errors="replace")  # place names can be non-Latin; never crash on print
    configure_logging()
    return asyncio.run(run(args.city, interests, args.limit, args.per_category, not args.no_photos))


if __name__ == "__main__":
    raise SystemExit(main())
