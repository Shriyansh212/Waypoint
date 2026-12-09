import html
import re

import httpx

from app.config import Settings
from app.models.geo import Photo
from app.tools._http import client_scope, now, request_json, resolve_settings

WIKIDATA_URL = "https://www.wikidata.org/w/api.php"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
THUMB_WIDTH = 800

_QID = re.compile(r"Q\d+")
_TAGS = re.compile(r"<[^>]+>")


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
