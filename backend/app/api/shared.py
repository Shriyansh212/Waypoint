"""Read-only access to a trip through its share link."""

from fastapi import APIRouter, HTTPException, Request, Response

from app.api.pdf import pdf_response
from app.models.trip import SharedRequest, SharedTripResponse, TripResult
from app.services.demo import PRIVATE_RESULT_FIELDS
from app.store import trips

router = APIRouter(prefix="/api/shared")


@router.get(
    "/{share_id}",
    # Debug and bookkeeping fields stay private even though the plan itself is public.
    response_model_exclude={"result": PRIVATE_RESULT_FIELDS},
)
async def get_shared_trip(share_id: str, request: Request) -> SharedTripResponse:
    doc = await trips.get_trip_by_share_id(request.app.state.db, share_id)
    if doc is None or not doc.get("result"):
        raise HTTPException(404, "This link is not valid or has been turned off.")
    return SharedTripResponse(
        status=doc["status"],
        request=SharedRequest.model_validate(doc["request"]),
        result=TripResult.model_validate(doc["result"]),
    )


@router.get("/{share_id}/pdf")
async def get_shared_pdf(share_id: str, request: Request) -> Response:
    doc = await trips.get_trip_by_share_id(request.app.state.db, share_id)
    if doc is None or not doc.get("result"):
        raise HTTPException(404, "This link is not valid or has been turned off.")
    return await pdf_response(request, doc)
