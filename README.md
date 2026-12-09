# Waypoint

[![CI](https://github.com/Shriyansh212/Waypoint/actions/workflows/ci.yml/badge.svg)](https://github.com/Shriyansh212/Waypoint/actions/workflows/ci.yml)

Turns a destination, dates and preferences into a day-by-day itinerary that is checked for
feasibility (opening hours, travel times, budget) before you see it.

## Local development

```powershell
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env
scripts\dev.ps1        # MongoDB (Docker), API on :8000, web on :5173
scripts\test.ps1       # backend tests (network access is blocked)
scripts\lint.ps1       # ruff check + format check
```

## Deploy

Three pieces: MongoDB Atlas (data), Render (API, Docker), Vercel (web). Do them in this order,
because each needs the address of the one before.

**1. MongoDB Atlas.** Create a free M0 cluster and a database user. Network Access: allow
`0.0.0.0/0` (Render's free tier has no fixed outbound address, so an allow-list cannot be
narrower; the database user's password is the protection). Copy the `mongodb+srv://...` string.

**2. Render (backend).** New > Blueprint, pick this repo; [render.yaml](render.yaml) builds
[backend/Dockerfile](backend/Dockerfile) (python:3.12-slim, `uv sync --locked`, OR-Tools from its
manylinux wheel). Health check: `GET /health` pings Mongo and returns 503 while it is
unreachable. Environment variables:

| Variable | Value |
|---|---|
| `LLM_PROVIDER` | `groq` (set in the blueprint) or `gemini`; the `claude` CLI does not exist on Render. Locally leave it as `claude_cli` |
| `GROQ_API_KEY` / `GEMINI_API_KEY` | key for the chosen provider |
| `LLM_MODEL` | optional model override (defaults: `openai/gpt-oss-120b` / `gemini-2.5-flash`) |
| `GEOAPIFY_KEY` | Geoapify key |
| `ORS_KEY` | OpenRouteService key |
| `MONGO_URL` | the Atlas connection string |
| `MONGO_DB` | `waypoint` |
| `CORS_ORIGINS` | the exact Vercel address, e.g. `https://waypoint.vercel.app` (comma-separate more; no trailing slash, never `*`; the app refuses to start with `*`) |
| `HTTP_USER_AGENT` | optional, e.g. `Waypoint/0.1 (you@example.com)`, so Wikimedia can contact you |

`VOYAGE_API_KEY` is not used.

**3. Vercel (frontend).** Import the repo with Root Directory `frontend` (Vite is detected;
[frontend/vercel.json](frontend/vercel.json) sends every path to the single-page app). One
variable, needed at build time:

| Variable | Value |
|---|---|
| `VITE_API_BASE_URL` | the Render address, e.g. `https://waypoint-api.onrender.com` (no trailing slash) |

Then put the Vercel address into `CORS_ORIGINS` on Render and redeploy it.

**Demo trips.** The landing page lists three finished trips (Jaipur 3 days, Goa 2, Varanasi 2)
read from static files in `frontend/public/demo-data/`, served by Vercel, so they open even
while Render is asleep. Regenerate them (live: Claude, Geoapify, ORS and Mongo from
`backend/.env`; a few dollars) and commit the result:

```powershell
cd backend
uv run python -m scripts.seed_demo              # plans what is missing, then exports
uv run python -m scripts.seed_demo --force      # plan all three again
uv run python -m scripts.seed_demo --export-only
```

## Multi-city trips

Send `legs` instead of `destination` and `end_date`: `{"start_date": "2027-02-09", "legs": [{"city": "Jaipur, RJ, India", "nights": 2}, {"city": "Agra, UP, India", "nights": 2}]}`. The trip runs from the start date for the sum of the nights (two to five cities). Each city is planned by the normal graph, side by side, with its own hotel and schedule. The day you move is shared: the last day of one city and the first of the next.

- **Transfers** ([backend/app/planning/transfers.py](backend/app/planning/transfers.py)): the road time is OpenRouteService driving time between the city centres. Rail and flight times are estimates from the straight-line distance (60 km/h plus 30 min for trains; 750 km/h plus 3 h of airport time for flights, offered from 400 km), always labelled "estimate", with search links that have both cities and the date filled in. The fastest option sets the times: a journey over 2.5 h leaves at 09:00, a shorter hop at 13:00. An hour of buffer is kept either side.
- **TRANSFER_DAY** (`validate_transfer_days`): in the city being left everything must be over by the departure; in the city reached nothing may start before the arrival. It runs on the joined plan, independently of the scheduler, which is only told the free hours per travel day.
- A total budget is split across the cities by nights. Must-dos per city are supported by the API (`legs[].must_do`) but not yet by the form.

## Data tools and test fixtures

`backend/app/tools/` holds the async data tools (geocode, search_places, place_details,
photo_for, travel_matrix, route_geometry, climate). Tests run against JSON files in
`backend/tests/fixtures/` and never touch the network.

To refresh the fixtures from the live APIs (the only code that makes real calls):

```powershell
cd backend
uv run python -m scripts.record_fixtures
```

Open-Meteo, Wikidata and Commons are recorded without keys. Geoapify and ORS need
`GEOAPIFY_KEY` / `ORS_KEY` in `backend/.env`. Any fixture containing a `_fixture` note was
written by hand from the API docs and is waiting to be replaced by a real recording.

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

- **backend:** ruff (check + format) and pytest. pytest runs with `--disable-socket`, so any
  test that tries to reach the network fails with `SocketBlockedError`.
- **frontend:** ESLint and a production build.
