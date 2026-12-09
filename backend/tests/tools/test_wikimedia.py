import copy

import httpx
import pytest

from app.tools import photo_for
from app.tools.wikimedia import _pick_filename


def router(load_fixture, *, claims=None, commons=None, seen=None):
    """Serve the recorded Wikidata and Commons responses by host."""
    claims = claims if claims is not None else load_fixture("photo_taj_mahal.1.json")
    commons = commons if commons is not None else load_fixture("photo_taj_mahal.2.json")

    def handler(request):
        if seen is not None:
            seen.append(request)
        body = claims if request.url.host == "www.wikidata.org" else commons
        return httpx.Response(200, json=body)

    return handler


def run_photo(run_async, make_client, settings, handler, qid="Q9141"):
    async def go():
        async with make_client(handler) as client:
            return await photo_for(qid, client=client, settings=settings)

    return run_async(go())


def test_photo_from_recorded_wikidata_and_commons_responses(
    run_async, make_client, settings, load_fixture
):
    seen = []
    photo = run_photo(run_async, make_client, settings, router(load_fixture, seen=seen))

    assert photo.url.startswith("https://thumb.wikimedia.org/")
    assert photo.original_url.startswith("https://upload.wikimedia.org/")
    assert (
        photo.source_url
        == "https://commons.wikimedia.org/wiki/File:Taj_Mahal,_Agra,_India_edit3.jpg"
    )
    assert photo.license == "CC BY-SA 3.0"
    assert photo.license_url == "https://creativecommons.org/licenses/by-sa/3.0"
    assert photo.author
    assert "<" not in photo.author and "&amp;" not in photo.author  # HTML stripped
    assert photo.source == "wikimedia_commons"
    assert photo.fetched_at.tzinfo is not None

    wikidata_req, commons_req = seen
    assert wikidata_req.url.params["entity"] == "Q9141"
    assert wikidata_req.url.params["property"] == "P18"
    # The recording holds two P18 claims: a normal one ("Taj Mahal (Edited).jpeg") and a
    # preferred one. The preferred rank must win.
    assert commons_req.url.params["titles"] == "File:Taj Mahal, Agra, India edit3.jpg"


def test_no_image_returns_none_without_calling_commons(
    run_async, make_client, settings, load_fixture
):
    seen = []
    handler = router(load_fixture, claims={"claims": {}}, seen=seen)
    assert run_photo(run_async, make_client, settings, handler) is None
    assert [r.url.host for r in seen] == ["www.wikidata.org"]


def test_invalid_wikidata_id_makes_no_request(run_async, make_client, settings, load_fixture):
    seen = []
    handler = router(load_fixture, seen=seen)
    assert run_photo(run_async, make_client, settings, handler, qid="not-a-qid") is None
    assert seen == []


def test_missing_commons_file_returns_none(run_async, make_client, settings, load_fixture):
    commons = {"query": {"pages": [{"title": "File:Gone.jpg", "missing": True}]}}
    handler = router(load_fixture, commons=commons)
    assert run_photo(run_async, make_client, settings, handler) is None


def test_photo_without_a_licence_is_not_returned(run_async, make_client, settings, load_fixture):
    commons = copy.deepcopy(load_fixture("photo_taj_mahal.2.json"))
    del commons["query"]["pages"][0]["imageinfo"][0]["extmetadata"]["LicenseShortName"]
    handler = router(load_fixture, commons=commons)
    assert run_photo(run_async, make_client, settings, handler) is None


def test_deprecated_claims_are_ignored_and_preferred_wins():
    def claim(name, rank):
        return {"rank": rank, "mainsnak": {"datavalue": {"value": name}}}

    entries = {
        "claims": {
            "P18": [
                claim("old.jpg", "deprecated"),
                claim("a.jpg", "normal"),
                claim("b.jpg", "preferred"),
            ]
        }
    }
    assert _pick_filename(entries) == "b.jpg"
    assert _pick_filename({"claims": {"P18": [claim("old.jpg", "deprecated")]}}) is None
    assert _pick_filename({"claims": {}}) is None


@pytest.mark.parametrize("qid", ["", "Q", "q9141", "Q9141x"])
def test_qid_must_be_well_formed(run_async, make_client, settings, load_fixture, qid):
    assert run_photo(run_async, make_client, settings, router(load_fixture), qid=qid) is None
