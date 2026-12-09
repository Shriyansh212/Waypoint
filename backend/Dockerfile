# Backend image for Render. Build context is backend/ (see ../render.yaml).
FROM python:3.12-slim

# uv resolves the exact versions in uv.lock; OR-Tools ships a manylinux wheel, so no compiler.
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Dependencies first so code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY app ./app

RUN useradd --system --create-home waypoint
USER waypoint

# Render sets $PORT. Behind its proxy, trust X-Forwarded-* so client addresses and https are right.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
