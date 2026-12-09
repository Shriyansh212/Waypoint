"""Type-ahead proxy. The browser asks us; we ask Geoapify, so the key never leaves the server."""

import logging

from fastapi import APIRouter, HTTPException, Query, Request

from app.models.geo import Suggestion
from app.tools import MissingApiKeyError, ToolError, autocomplete

router = APIRouter(prefix="/api/places")
logger = logging.getLogger("waypoint.places")


async def _suggest(request: Request, text: str, **kwargs) -> list[Suggestion]:
    try:
        return await autocomplete(text.strip(), settings=request.app.state.settings, **kwargs)
    except MissingApiKeyError:
        raise HTTPException(503, "Place search is not configured.") from None
    except ToolError as exc:
        # Messages from the tools never carry the key, but keep the detail in the log only.
        logger.warning("autocomplete failed: %s", exc)
        raise HTTPException(502, "Place search is unavailable right now.") from None


@router.get("/cities")
async def cities(request: Request, q: str = Query(min_length=2, max_length=80)) -> list[Suggestion]:
    return await _suggest(request, q, cities_only=True, limit=6)


@router.get("/search")
async def search(
    request: Request,
    q: str = Query(min_length=2, max_length=80),
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
) -> list[Suggestion]:
    """Places inside the chosen city, for picking must-dos."""
    return await _suggest(request, q, near=(lat, lon), limit=8)
