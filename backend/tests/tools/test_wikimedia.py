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


# ---- Wikipedia tag and Commons `image` routes (recorded from Jaipur's OSM data) ----------

from app.tools.wikimedia import (  # noqa: E402
    parse_commons_file,
    parse_wikipedia_tag,
    photo_for_commons_file,
    photo_for_wikipedia,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "https://upload.wikimedia.org/wikipedia/commons/9/96/Surajpol_Gate.png",
            "Surajpol Gate.png",
        ),
        (
            "https://upload.wikimedia.org/wikipedia/commons/thumb/9/96/Surajpol_Gate.png/800px-Surajpol_Gate.png",
            "Surajpol Gate.png",
        ),
        ("https://commons.wikimedia.org/wiki/File:Taj_Mahal%2C_Agra.jpg", "Taj Mahal, Agra.jpg"),
        ("File:Taj Mahal.jpg", "Taj Mahal.jpg"),
        ("file:Taj_Mahal.jpg", "Taj Mahal.jpg"),
        (
            "http://online.mnit.ac.in/About_Jaipur/images/panchbatti/panch1.jpg",
            None,
        ),  # no licence info
        ("https://example.org/wikipedia/commons/9/96/x.png", None),
        ("Category:Taj Mahal", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_commons_file(value, expected):
    assert parse_commons_file(value) == expected


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("fr:Fort Nahargarh", ("fr", "Fort Nahargarh")),
        ("en:City Palace, Jaipur", ("en", "City Palace, Jaipur")),
        ("EN:Foo", ("en", "Foo")),
        ("zh-yue:Foo", ("zh-yue", "Foo")),
        ("Fort Nahargarh", None),  # no language prefix
        ("fr:", None),
        ("a:b", None),
        ("evil.com/x:Foo", None),  # the language becomes a hostname; reject anything odd
        ("en.wikipedia.org:Foo", None),
        (None, None),
    ],
)
def test_parse_wikipedia_tag(tag, expected):
    assert parse_wikipedia_tag(tag) == expected


def test_photo_from_a_wikipedia_tag_follows_article_to_wikidata_to_image(
    run_async, make_client, settings, load_fixture
):
    seen = []
    by_host = {
        "fr.wikipedia.org": load_fixture("photo_nahargah_wikipedia.1.json"),
        "www.wikidata.org": load_fixture("photo_nahargah_wikipedia.2.json"),
        "commons.wikimedia.org": load_fixture("photo_nahargah_wikipedia.3.json"),
    }

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=by_host[request.url.host])

    async def go():
        async with make_client(handler) as client:
            return await photo_for_wikipedia("fr:Fort Nahargarh", client=client, settings=settings)

    photo = run_async(go())
    assert photo is not None and photo.license
    assert [r.url.host for r in seen] == [
        "fr.wikipedia.org",
        "www.wikidata.org",
        "commons.wikimedia.org",
    ]
    assert seen[0].url.params["titles"] == "Fort Nahargarh"
    assert seen[1].url.params["entity"] == "Q2723401"  # resolved from the article
    assert (
        seen[2].url.params["titles"]
        == by_host["commons.wikimedia.org"]["query"]["pages"][0]["title"]
    )


def test_wikipedia_article_without_a_wikidata_item_returns_none(run_async, make_client, settings):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"query": {"pages": [{"title": "X", "missing": True}]}})

    async def go():
        async with make_client(handler) as client:
            return await photo_for_wikipedia("en:X", client=client, settings=settings)

    assert run_async(go()) is None
    assert len(seen) == 1  # stopped before Wikidata


def test_malformed_wikipedia_tag_makes_no_request(run_async, make_client, settings):
    seen = []

    async def go():
        async with make_client(lambda r: seen.append(r) or httpx.Response(200, json={})) as client:
            return await photo_for_wikipedia("evil.com/x:Foo", client=client, settings=settings)

    assert run_async(go()) is None
    assert seen == []


def test_a_commons_image_tag_whose_file_was_deleted_returns_none(
    run_async, make_client, settings, load_fixture
):
    # Recorded: Suraj Pol Gate's OSM `image` URL points at a Commons file that no longer exists.
    body = load_fixture("photo_suraj_pol_file.1.json")

    async def go():
        async with make_client(lambda r: httpx.Response(200, json=body)) as client:
            return await photo_for_commons_file(
                "Surajpol Gate.png", client=client, settings=settings
            )

    assert body["query"]["pages"][0]["missing"] is True
    assert run_async(go()) is None


def test_a_live_commons_file_gives_a_photo_directly(run_async, make_client, settings, load_fixture):
    body = load_fixture("photo_taj_mahal.2.json")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=body)

    async def go():
        async with make_client(handler) as client:
            return await photo_for_commons_file(
                "Taj Mahal, Agra, India edit3.jpg", client=client, settings=settings
            )

    photo = run_async(go())
    assert photo.license == "CC BY-SA 3.0"
    assert len(seen) == 1  # no Wikidata hop
    assert seen[0].url.params["titles"] == "File:Taj Mahal, Agra, India edit3.jpg"
