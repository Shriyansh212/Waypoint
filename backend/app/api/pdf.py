"""PDF download for a trip, by id or by share link. Same openness as reading the trip itself."""

import re

from fastapi import HTTPException, Request, Response

from app.services.pdf import NotReady, fingerprint


def _filename(doc: dict) -> str:
    city = (doc.get("result") or {}).get("city") or "trip"
    return re.sub(r"[^A-Za-z0-9]+", "-", city).strip("-").lower() or "trip"


async def pdf_response(request: Request, doc: dict) -> Response:
    """The cached PDF for this plan version (rendered on first request). 409 if not finished."""
    service = request.app.state.pdf
    etag = f'"{fingerprint(doc)}"'
    if doc.get("status") == "complete" and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    try:
        pdf, key, cached = await service.pdf_for(doc)
    except NotReady:
        raise HTTPException(409, "The plan is not finished yet.") from None
    except RuntimeError:
        raise HTTPException(500, "The PDF could not be produced.") from None
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="waypoint-{_filename(doc)}.pdf"',
            "ETag": f'"{key}"',
            "Cache-Control": "private, no-cache",
            "X-PDF-Cache": "hit" if cached else "miss",
        },
    )
