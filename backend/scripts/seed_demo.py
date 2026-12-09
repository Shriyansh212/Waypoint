"""Plan the three demo trips and export them as static files for the landing page.

Run from backend/ against the database in .env (live: Claude, Geoapify, ORS, Mongo):
    uv run python -m scripts.seed_demo            # plan what is missing, then export
    uv run python -m scripts.seed_demo --force    # plan all three again
    uv run python -m scripts.seed_demo --export-only   # re-export from Mongo, no planning

Each trip is stored in Mongo with demo=True and a demo_slug (so it also opens at /trips/<id>
with chat when the backend is awake), and written to frontend/public/demo-data/<slug>.json plus
index.json. Commit those files: Vercel serves them without the backend, which is what lets
reviewers see results while Render is still waking up.
"""

import argparse
import asyncio
import json
import secrets
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from app.config import get_settings
from app.graph import UserRequest
from app.services.demo import export_trip, make_card
from app.services.trip_runner import TripRunner
from app.store import trips
from app.store.mongo import create_client

OUT_DIR = Path(__file__).resolve().parents[2] / "frontend" / "public" / "demo-data"

# Dates are fixed so the seed is reproducible; they are placeholders for "a trip like this".
DEMOS: list[tuple[str, str, dict]] = [
    (
        "jaipur",
        "Jaipur in 3 days",
        {
            "destination": "Jaipur",
            "start_date": date(2027, 2, 9),
            "end_date": date(2027, 2, 11),
            "interests": ["history", "food", "markets"],
            "pace": "balanced",
            "travellers": 2,
            "must_do": ["Amber Fort", "City Palace"],
        },
    ),
    (
        "goa",
        "Goa in 2 days",
        {
            "destination": "Panaji, Goa, India",  # "Goa" alone geocodes to the whole state
            "start_date": date(2027, 2, 13),
            "end_date": date(2027, 2, 14),
            "interests": ["history", "religion", "food"],
            "pace": "relaxed",
            "travellers": 2,
        },
    ),
    (
        "varanasi",
        "Varanasi in 2 days",
        {
            "destination": "Varanasi",
            "start_date": date(2027, 2, 16),
            "end_date": date(2027, 2, 17),
            "interests": ["religion", "history", "food"],
            "pace": "balanced",
            "travellers": 1,
        },
    ),
]


async def find_demo(db, slug: str) -> dict | None:
    doc = await db[trips.TRIPS].find_one({"demo_slug": slug, "status": "complete"})
    return doc if doc and doc.get("result") else None


async def plan(db, settings, slug: str, spec: dict) -> dict:
    request = UserRequest(**spec)
    # a re-plan replaces the pinned trip; the old one stays in Mongo but is no longer a demo
    await db[trips.TRIPS].update_many(
        {"demo_slug": slug}, {"$unset": {"demo": "", "demo_slug": ""}}
    )
    trip_id = secrets.token_hex(8)
    await trips.create_trip(db, trip_id, request.model_dump(mode="json"), datetime.now(UTC))
    await db[trips.TRIPS].update_one({"_id": trip_id}, {"$set": {"demo": True, "demo_slug": slug}})
    await TripRunner(db, settings).run(trip_id, request)
    doc = await trips.get_trip(db, trip_id)
    if not doc or doc["status"] != "complete" or not doc.get("result"):
        raise SystemExit(
            f"{slug}: planning ended as {doc and doc['status']}: {doc and doc['error']}"
        )
    return doc


async def main(force: bool, export_only: bool, only: list[str] | None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    settings = get_settings()
    mongo = create_client(settings)
    db = mongo[settings.mongo_db]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cards = []
    try:
        for slug, title, spec in DEMOS:
            doc = None if (force and (not only or slug in only)) else await find_demo(db, slug)
            if doc is None and export_only:
                print(f"{slug}: no stored demo trip; run without --export-only")
                return 1
            if doc is None:
                print(f"{slug}: planning ...", flush=True)
                doc = await plan(db, settings, slug, spec)
            else:
                print(f"{slug}: using stored trip {doc['_id']}")
            card = make_card(slug, title, doc["request"], doc["result"])
            data = export_trip(doc["request"], doc["result"])
            (OUT_DIR / f"{slug}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            cards.append(card.model_dump(mode="json"))
            print(f"{slug}: {card.days} days, {card.stops} stops, cover={bool(card.cover)}")
        (OUT_DIR / "index.json").write_text(
            json.dumps(cards, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    finally:
        await mongo.close()
    print(f"wrote {len(cards)} demo trips to {OUT_DIR}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--export-only", action="store_true")
    ap.add_argument("--only", nargs="*", help="with --force: re-plan just these slugs")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.force, a.export_only, a.only)))
