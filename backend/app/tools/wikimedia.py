import html
import re
from urllib.parse import unquote

import httpx

from app.config import Settings
from app.models.geo import Photo
from app.tools._http import client_scope, now, request_json, resolve_settings

WIKIDATA_URL = "https://www.wikidata.org/w/api.php"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
THUMB_WIDTH = 800

_QID = re.compile(r"Q\d+")
_TAGS = re.compile(r"<[^>]+>")
# OSM `image` values that point at Wikimedia Commons. Anything else (a random website's
# JPEG) has no known licence or author, so we cannot show it.
_COMMONS_UPLOAD = re.compile(
    r"https?://upload\.wikimedia\.org/wikipedia/commons/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/([^/?#]+)",
    re.IGNORECASE,
)
_COMMONS_PAGE = re.compile(r"https?://commons\.wikimedia\.org/wiki/File:([^?#]+)", re.IGNORECASE)
# The language comes from an untrusted OSM tag and becomes a hostname, so keep it strict.
_LANG = re.compile(r"[a-z]{2,3}(?:-[a-z]{2,8})?")


def parse_commons_file(value: str | None) -> str | None:
    """A Commons file name from an OSM `image` / `wikimedia_commons` value, else None.

    Accepts `File:Name.jpg`, upload.wikimedia.org URLs (including thumbnails) and
    commons.wikimedia.org file-page URLs. Categories and foreign hosts return None.
    """
    if not value:
        return None
    value = value.strip()
    if value.lower().startswith("file:"):
        name = value[5:]
    elif match := _COMMONS_UPLOAD.match(value) or _COMMONS_PAGE.match(value):
        name = unquote(match.group(1))
    else:
        return None
    name = name.replace("_", " ").strip()
    return name or None


def parse_wikipedia_tag(tag: str | None) -> tuple[str, str] | None:
    """(language, title) from an OSM `wikipedia` tag like "fr:Fort Nahargarh", else None."""
    if not tag:
        return None
    language, separator, title = tag.partition(":")
    language, title = language.strip().lower(), title.strip()
    if not separator or not title or not _LANG.fullmatch(language):
        return None
    return language, title


async def photo_for(
    wikidata_id: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> Photo | None:
    """Main image (P18) of a Wikidata item, with Commons attribution.

    Returns None when the item has no image, the file is gone, or Commons gives no licence
    (a photo we cannot attribute must not be shown).
    """
    if not _QID.fullmatch(wikidata_id):
        return None
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        return await _photo_for_qid(http, wikidata_id)


async def photo_for_commons_file(
    filename: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> Photo | None:
    """Attribution and renditions for a named Commons file (e.g. from an OSM `image` tag)."""
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        return await _commons_photo(http, filename)


async def photo_for_wikipedia(
    tag: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> Photo | None:
    """Photo for an OSM `wikipedia` tag: article -> Wikidata item -> its main image."""
    parsed = parse_wikipedia_tag(tag)
    if parsed is None:
        return None
    language, title = parsed
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            f"https://{language}.wikipedia.org/w/api.php",
            label="wikipedia pageprops",
            params={
                "action": "query",
                "prop": "pageprops",
                "ppprop": "wikibase_item",
                "titles": title,
                "redirects": 1,
                "format": "json",
                "formatversion": 2,
            },
        )
        pages = (data.get("query") or {}).get("pages") or []
        qid = ((pages[0].get("pageprops") or {}).get("wikibase_item")) if pages else None
        if not isinstance(qid, str) or not _QID.fullmatch(qid):
            return None
        return await _photo_for_qid(http, qid)


async def _photo_for_qid(http: httpx.AsyncClient, wikidata_id: str) -> Photo | None:
    claims = await request_json(
        http,
        "GET",
        WIKIDATA_URL,
        label="wikidata claims",
        params={
            "action": "wbgetclaims",
            "entity": wikidata_id,
            "property": "P18",
            "format": "json",
        },
    )
    filename = _pick_filename(claims)
    if filename is None:
        return None
    return await _commons_photo(http, filename)


async def _commons_photo(http: httpx.AsyncClient, filename: str) -> Photo | None:
    info = await request_json(
        http,
        "GET",
        COMMONS_URL,
        label="commons imageinfo",
        params={
            "action": "query",
            "titles": f"File:{filename}",
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": THUMB_WIDTH,
            "format": "json",
            "formatversion": 2,
        },
    )
    return _to_photo(info)


def _pick_filename(claims: dict) -> str | None:
    """Preferred-rank claim first, then normal; deprecated claims are ignored."""
    entries = (claims.get("claims") or {}).get("P18") or []
    for rank in ("preferred", "normal"):
        for entry in entries:
            if entry.get("rank", "normal") != rank:
                continue
            value = (entry.get("mainsnak") or {}).get("datavalue", {}).get("value")
            if isinstance(value, str) and value:
                return value
    return None


def _to_photo(info: dict) -> Photo | None:
    pages = (info.get("query") or {}).get("pages") or []
    if not pages or pages[0].get("missing") or not pages[0].get("imageinfo"):
        return None
    image = pages[0]["imageinfo"][0]
    meta = image.get("extmetadata") or {}
    license_name = _meta(meta, "LicenseShortName")
    if not license_name:
        return None
    original = image["url"]
    return Photo(
        url=image.get("thumburl") or original,
        original_url=original,
        author=_meta(meta, "Artist") or _meta(meta, "Credit") or "Unknown",
        license=license_name,
        license_url=_meta(meta, "LicenseUrl"),
        source_url=image.get("descriptionurl") or original,
        fetched_at=now(),
    )


def _meta(meta: dict, field: str) -> str | None:
    value = (meta.get(field) or {}).get("value")
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", html.unescape(_TAGS.sub("", value))).strip()
    return text or None


# ---- a photo for a place with no Wikidata / Commons tag ----------------------------------------

WIKIPEDIA_URL = "https://en.wikipedia.org/w/api.php"
NEARBY_RADIUS_M = 300
# Words that name a kind of place, not the place: "Fort" must not match every fort.
_GENERIC = frozenset(
    "the of and de la le el al fort temple mall museum park market palace gate garden gardens "
    "lake beach church mosque square road street city old new national memorial tomb hotel "
    "restaurant cafe bazaar bazar".split()
)
_WORD = re.compile(r"[a-z0-9]+")


def _tokens(name: str) -> set[str]:
    return set(_WORD.findall(name.casefold()))


def names_match(place_name: str, article_title: str) -> bool:
    """Do these two names refer to the same place? One name's words must all appear in the
    other, and at least one of them must be a distinctive word (not "fort", "mall", ...), so an
    article about something merely nearby is never taken for the place."""
    a, b = _tokens(place_name), _tokens(article_title)
    if not a or not b:
        return False
    smaller, larger = (a, b) if len(a) <= len(b) else (b, a)
    return smaller <= larger and bool(smaller - _GENERIC)


async def photo_for_name_near(
    name: str,
    lat: float,
    lon: float,
    *,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> Photo | None:
    """The lead image of the Wikipedia article about `name`, found by position.

    Looks only at articles within a few hundred metres and takes one whose title matches the
    place's name, so the picture is of that place. The file's author and licence come from
    Commons as for every other photo, and without them nothing is returned.
    """
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            WIKIPEDIA_URL,
            label="wikipedia nearby",
            params={
                "action": "query",
                "generator": "geosearch",
                "ggscoord": f"{lat}|{lon}",
                "ggsradius": NEARBY_RADIUS_M,
                "ggslimit": 10,
                "prop": "pageimages",
                "piprop": "name",
                "format": "json",
                "formatversion": 2,
            },
        )
        for page in (data.get("query") or {}).get("pages") or []:
            image = page.get("pageimage")
            if isinstance(image, str) and names_match(name, str(page.get("title", ""))):
                return await _commons_photo(http, image)
    return None
