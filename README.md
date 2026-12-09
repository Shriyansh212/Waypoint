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
