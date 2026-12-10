"""How many trip generations this browser has left today."""

from fastapi import APIRouter, Request

from app.api.deps import principal
from app.models.quota import Quota

router = APIRouter(prefix="/api")


@router.get("/quota")
async def quota(request: Request) -> Quota | None:
    """Today's allowance for the caller; null when this server does not limit generations."""
    limiter = getattr(request.app.state, "limiter", None)
    return await limiter.peek(await principal(request)) if limiter else None
