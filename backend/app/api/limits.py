"""The 429 answer when today's generations are used up."""

from fastapi.responses import JSONResponse

from app.services.ratelimit import QuotaExceeded


def too_many(exc: QuotaExceeded) -> JSONResponse:
    quota = exc.quota
    return JSONResponse(
        {
            "detail": "You have used today's trip generations. They reset at midnight UTC.",
            "quota": quota.model_dump(mode="json"),
        },
        status_code=429,
        headers={"Retry-After": str(exc.retry_after)},
    )
