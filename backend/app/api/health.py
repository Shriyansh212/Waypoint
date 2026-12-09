from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    try:
        await request.app.state.mongo.admin.command("ping")
    except PyMongoError:
        return JSONResponse({"status": "ok", "db": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok", "db": "connected"})
