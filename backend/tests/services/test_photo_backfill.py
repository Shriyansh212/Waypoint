from datetime import UTC, datetime, timedelta

from app.models.geo import Photo
from app.services import photo_backfill
from app.services.photo_backfill import MAX_TRIES, claim, missing_photo_ids

NOW = datetime(2026, 12, 10, tzinfo=UTC)

PHOTO = {
    "url": "https://upload.wikimedia.org/x.jpg",
    "original_url": "https://upload.wikimedia.org/original.jpg",
    "author": "A",
    "license": "CC BY 4.0",
    "license_url": None,
    "source_url": "https://commons.wikimedia.org/wiki/File:x.jpg",
    "fetched_at": "2026-12-10T00:00:00+00:00",
}


def doc(photo=None, status="complete"):
    return {
        "_id": "t1",
        "status": status,
        "result": {
            "days": [{"stops": [{"place_id": "p1"}]}],
            "places": [
                {"id": "p1", "name": "Fort", "photo": photo},
                {"id": "p2", "name": "Not in the plan", "photo": None},
            ],
        },
    }


def test_only_planned_places_without_a_photo_are_missing():
    assert missing_photo_ids(doc()) == {"p1"}
    assert missing_photo_ids(doc(photo=PHOTO)) == set()
    assert missing_photo_ids(doc(status="running")) == set()


def test_a_retry_is_claimed_once_a_minute_and_a_few_times_in_all(run_async, fake_db):
    async def go():
        await fake_db["trips"].insert_one(doc())
        assert await claim(fake_db, "t1", NOW)
        assert not await claim(fake_db, "t1", NOW + timedelta(seconds=10))  # too soon
        for i in range(1, MAX_TRIES):
            assert await claim(fake_db, "t1", NOW + timedelta(minutes=i))
        assert not await claim(fake_db, "t1", NOW + timedelta(minutes=30))  # used them all

    run_async(go())


def test_photos_found_later_are_stored_on_the_trip(run_async, fake_db, monkeypatch):
    place_doc = {
        "_id": "p1",
        "source": "geoapify",
        "fetched_at": NOW,
        "name": "Fort",
        "lat": 26.9,
        "lon": 75.8,
        "categories": [],
    }

    async def fake_photos(places, *, db, settings=None, client=None):
        return {p.id: Photo.model_validate(PHOTO) for p in places}

    monkeypatch.setattr(photo_backfill, "photos_for_places", fake_photos)

    async def go():
        await fake_db["trips"].insert_one(doc())
        await fake_db["places"].insert_one(place_doc)
        assert await photo_backfill.backfill(fake_db, "t1") == 1
        stored = await fake_db["trips"].find_one({"_id": "t1"})
        assert stored["result"]["places"][0]["photo"]["url"] == PHOTO["url"]
        assert stored["result"]["places"][1]["photo"] is None

    run_async(go())
