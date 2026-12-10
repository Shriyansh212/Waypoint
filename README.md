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
| `GOOGLE_CLIENT_ID` | the Google OAuth web client id (see Accounts); empty turns sign-in off |
| `GROUP_SECRET` | any long random string; signs group invite and member links (see Group trips) |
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

## Editing a plan

`PATCH /api/trips/{id}/items` takes `{"operations": [...]}` (1 to 10, applied together as one change):

| operation | meaning |
| --- | --- |
| `{"op": "move", "place_id": "...", "day": 2, "position": 1}` | put a stop on trip day 2 (1 = the first day), optionally as the 1st stop; a position past the end means last |
| `{"op": "remove", "place_id": "..."}` | take a stop out; it is listed under "Left out" as removed by the traveller |
| `{"op": "pin", "place_id": "...", "time": "11:30"}` | the visit starts exactly then (`"time": null` unpins; `day` also moves it) |

Only the scheduler and the validator run again; there are no LLM calls ([backend/app/services/plan_edit.py](backend/app/services/plan_edit.py)). Every stop already in the plan keeps its day, so one edit does not reshuffle the trip, and the scheduler gets the new constraints as hard limits: a fixed day, a fixed start time (a pin), a fixed position, and "never drop this" for every stop. Times, travel and lunch are recomputed, the road line is re-fetched for the days that changed, and the checks are re-run. A multi-city trip edits one city at a time and leaves the others and the transfers alone.

- **A change that does not fit is not saved.** The API answers `409` with `{"rejected": true, "problems": [...], "violations": [...], "suggestions": [...]}`. Each suggestion was tried and works: remove the lowest-priority stop of the crowded day, or move it to another day. Send its `operation` together with the original ones to apply it. Must-dos and the stop being edited are never suggested for removal. If the plan already had errors, an edit is accepted as long as it adds no new ones.
- **History.** Each saved edit pushes the state it replaced onto `versions[]` (the latest 10, kept on the trip document). `POST /api/trips/{id}/undo` restores the newest one; `GET /api/trips/{id}/versions` lists them. Pins are kept with the version. A write only lands if the trip is unchanged since it was read (`rev`), so two tabs cannot overwrite each other; the loser gets a `409` to retry.
- **What an edit needs** is stored with the trip when it is planned (`plan_data`: opening hours and the travel matrix per city, never returned by the API). Trips planned before this existed report `editable: false` and a `409` explaining that they must be planned again.
- Order within a day is only fixed for the edit that asks for a `position`; a later edit may reorder a day to cut travel. Pins stay.
- The day introductions and tips written by the LLM are not rewritten after an edit.

In the page, drag a stop's handle onto another day's tab or onto another card to reorder, or use **Edit** on a card (move to day, pin a start time, remove) for keyboard and touch use. The page shows "Re-checking your plan…", then the new times and the updated constraints panel, or the refusal with its fix buttons. **Undo last change** appears once there is something to undo. Share links and the demo trips stay read-only.

### Editing from the chat

The assistant has two more tools ([backend/app/chat/](backend/app/chat/)). `modify_plan(operations)` takes the same operations as `PATCH /items` plus `add` (`{"op": "add", "place_id": "...", "day": 2, "duration_min": 90}`, for a place we already hold), but it only checks them: it runs the editor's dry run (`TripEditor.preview`: the same scheduler and validator, nothing saved) and remembers the last check that worked as a proposal. `find_places(category, city)` fetches candidates for a category the plan lacks (the interest categories, plus `beaches`), which the assistant can then propose to add.

- **Nothing changes without a click.** There is no apply path in the chat. A good check ends the answer with a `proposal` event (the operations, a sentence per operation written by code, the days as they would be, the checks after). The page shows it with **Apply this change** and **No thanks**; Apply calls `PATCH /items` with exactly those operations, so there is one code path for every edit, and the result is undoable.
- **The model never types an id.** It names places by short refs from `get_trip` (`p3` a stop, `x1` a left-out place) or `find_places` (`c2`); code maps them back, and an unknown ref is an error.
- **After applying**, the panel says what changed and how many checks pass now. If the plan no longer fits, it explains why and offers the checked alternatives as buttons.
- **A check that fails** gives the assistant the reasons and the alternatives that were tried; it explains them, may check an alternative, and no proposal (no button) exists unless the last check worked.
- The `beaches` category (Geoapify `beach`) has not been probed against the live API like the other categories.

## Weather-aware swaps

Each place is tagged **indoor**, **outdoor** or **mixed** from its categories ([backend/app/services/weather.py](backend/app/services/weather.py): museums, cafes and malls are indoor; parks, viewpoints and beaches outdoor; forts, temples and markets mixed). Only the places whose categories say nothing go to a model, once, and those tags are stored as `inferred` and labelled "we guessed" in the banner.

For a trip starting within 16 days (or under way), the Open-Meteo forecast gives the rain chance **per hour**. An outdoor stop is at risk when the chance at any hour of its visit is at or over `RAIN_THRESHOLD_PCT` (default 60). Mixed places are not treated as at risk. For each stop at risk the check tries, in order: swapping it with an indoor stop of another day whose daytime (09:00-18:00) is below the threshold, then replacing it with a new indoor place (museums, art). Every try goes through the trip editor's schedule + validate path and is kept only if the plan stays valid and fewer outdoor stops are in the rain.

- **When it runs:** when a trip is opened (`POST /api/trips/{id}/weather/check`, reusing a check made in the last 3 hours unless `?force=true`) and once a day for every editable trip starting within the window (in the API process, `WEATHER_JOB_INTERVAL_HOURS`, 0 = off). A free host that sleeps can miss the daily run, so `uv run python -m scripts.weather_job` does the same once, for a Render cron job or similar.
- **Nothing is applied by the check.** The trip's `weather` field holds `status` (`proposal`, `no_fix`, `clear`, `dismissed`, `stale`, `not_in_range`, `unavailable`), the stops at risk and the proposal. The banner's **Accept swap** sends the proposal's operations to `PATCH /items` (re-checked, undoable) and then checks again; **No thanks** (`POST .../weather/dismiss`) remembers that proposal so the daily job does not offer the same swap for the same forecast again. A proposal made before a later edit is reported as `stale`.
- Tests use a fixture forecast and a scripted model, never real weather.
- **Staging:** `FORECAST_FIXTURE=rain` replaces the forecast with a canned one (every day wet 08:00-19:00, [backend/app/tools/forecast_fixture.py](backend/app/tools/forecast_fixture.py)), so the banner can be seen on demand: plan a trip that starts within 16 days and open it. The server logs a warning at start. Never set it in production.
- Limits: forecasts change, so a proposal reflects the forecast at check time; swaps stay inside one city; a replacement place has no cost estimate; the indoor search relies on the `museums` and `art` categories.

## Group trips

The organiser creates a group (`/groups/new`), becomes member `m1` and shares an **invite link** (`/join/<token>`). Each person joins with a name (no account), then submits a **budget range** (per person), **weighted interests** (1-5), **must-dos** and **dealbreakers**. The organiser plans when enough people have submitted.

- **Tokens, not accounts.** Links carry an HMAC-signed token ([backend/app/services/group_token.py](backend/app/services/group_token.py)) under `GROUP_SECRET` (set it on Render; without it a random secret is made at each start, so old links stop working after a restart). Three kinds: *invite* (can only join; expires after `GROUP_INVITE_DAYS`, 30 by default, and the organiser can replace it: `POST /api/groups/{id}/invite/rotate`), *member* and *organiser*. Every call takes `?token=`. Treat the links like passwords.
- **Merging** ([backend/app/services/group_merge.py](backend/app/services/group_merge.py)): budget = the lowest member maximum, times the number of people; interests = weights added up across members (top five, so the Geoapify searches stay few); dealbreakers = everyone's, as **hard filters** applied to the candidates before the picker sees them (a term can be an interest, a category word such as `zoo`, or a word in a name; a dealbreaker also beats someone else's must-do, which is then reported as unmatched); every member's must-dos are must-dos (the planner never drops those), remembering who asked.
- **pick_places** gets the merged profile (each member's weights, who asked for which must-do, the dealbreakers) and must return, per stop, the member ids it `serves`. Code keeps only known ids, always adds whoever asked for a must-do, and fills in members by interest when the model named nobody (with a warning event).
- **Fairness panel:** for each member, the weighted share of their interests that have at least one scheduled stop, the share of their must-dos in the plan, how many stops were chosen for them, and what is missing.
- **Voting.** After planning, up to three *contested* stops (not must-dos; they leave some member out) get a ballot with the stop in the plan plus one or two alternatives that suit someone it leaves out. Each member votes once (changeable; votes are hidden until the ballot closes). When everyone who submitted has voted, or the organiser closes the vote, the plurality winner (a tie keeps the stop already in the plan) goes through the trip editor: a new stop replaces the old on the same day and position, a stop that keeps its place is pinned at its time, and the scheduler and validator re-run (no LLM). If all winners do not fit together each is tried alone; one that cannot be scheduled is marked failed with the reason and the plan keeps the old stop.
- **Live updates:** `GET /api/groups/{id}/events?token=` is a Server-Sent Events stream (joins, submissions, planning, votes, applied votes), replayed from `Last-Event-ID`. Each event only says that something changed; the page re-reads the group. A stream ends after five minutes and the browser reconnects by itself.
- Group trips are single-city, and a group is planned again from scratch (new trip, votes reset) when the organiser presses *Plan again*.
- Limits: the alternatives come from the candidates found for the plan, so a very small city may have none (then there is no ballot); a voted-in stop has no cost estimate; a member who has not submitted is left out of that plan; real-model behaviour of the `serves` field is untested (the backend tests use a scripted model).

## Accounts

**Sign-in is Google's** (the "Sign in with Google" button), not an emailed magic link. A magic link needs a mail provider and a verified sending domain: a sandbox sender only delivers to its owner and a new domain lands in spam, which a free-tier deployment cannot fix. Google's button needs one public client id; the page gets a signed ID token and [backend/app/services/accounts.py](backend/app/services/accounts.py) verifies it (signature, issuer, audience, expiry, verified email) before anything else happens. The cost: users need a Google account.

- **Session:** a random token in an `httpOnly` cookie (`wp_session`, Secure, SameSite=Lax by default). Only its SHA-256 hash is stored, so a copy of the database cannot be replayed, and signing out deletes the row. Sessions last `SESSION_DAYS` (30).
- **CSRF:** a write that carries a Waypoint cookie must also carry the header `X-Waypoint` (the pages add it); a form on another site cannot, and a script from another origin is refused by CORS (exact origins, credentials allowed).
- **Ownership:** a trip has an `owner_id`. A trip planned before signing in belongs to the browser's `wp_anon` cookie until that browser signs in, and then it is claimed (listed under **My trips**). A trip from before accounts has no owner: anyone can read it, nobody can change it until a signed-in user claims it (`POST /api/trips/{id}/claim`, only while nobody owns it).
- **Who may write:** `PATCH /items`, `/undo` and the weather check and dismiss need the owner, or a member of the group the trip was planned for (the group's token as `?group_token=`); sharing and unsharing need the owner. A caller who is not signed in gets 401 when an account owns the trip (so the page can offer sign-in), otherwise 403. Reading a trip stays open to whoever has its id; **share links** stay read-only (`/api/shared/{id}`, never a write) and the owner can revoke them.
- **Allowance:** planning a trip or a group costs one generation. Signed-in users get `GENERATIONS_PER_DAY` (5) per UTC day, anonymous visitors `ANON_GENERATIONS_PER_DAY` (2) per browser cookie and `IP_LIMIT_PER_DAY` (10) per address, so clearing cookies does not reset it (behind Render the address is the last `X-Forwarded-For` entry, the one its proxy added). The counts are one Mongo document per key per day, taken with a conditional `$inc`, so simultaneous requests cannot overspend. A refused request is a 429 with `Retry-After`; `GET /api/me` and every create response carry `quota` (limit, used, remaining, resets_at) and the header shows what is left. A request refused as invalid, or a group plan that could not start, costs nothing; a plan that starts and then fails still counts.
- **Setup:** create an OAuth client id (Web application) in Google Cloud Console, add your site as an authorised JavaScript origin, and set `GOOGLE_CLIENT_ID` on Render. Empty means sign-in is off and everyone is anonymous.
- **Cookies across sites:** a page on `vercel.app` calling an API on `onrender.com` is cross-site, and a Lax cookie is not sent on such a request: the trip you just planned then looks like someone else's and cannot be edited, shared or chat-edited (found by the live acceptance run). `SESSION_COOKIE_SAMESITE` is therefore `auto` by default: `none` (with Secure) when the page's host differs from the API's, `lax` otherwise; set `lax` or `none` to force one. That works in Chrome and Edge; Safari and Firefox block third-party cookies whatever the attribute says, so the robust setup is one site: the Vercel rewrite of `/api/*` in [frontend/vercel.json](frontend/vercel.json) with `VITE_API_BASE_URL` left **empty** in the Vercel project settings (while it is set, the page calls Render directly and the rewrite is unused).
- Limits: the chat assistant is not rate-limited by this allowance; a signed-in user's other devices need Google sign-in again; there is no account deletion or email change yet.

## PDF export

`GET /api/trips/{id}/pdf` (and `GET /api/shared/{share_id}/pdf` for a share link) returns the finished plan as a print layout: a cover (city, dates, a map of every stop), one page per day (static map, times, places, tips, each photo with its author and licence), then the stay, climate, packing and constraints summary, and a credits page (data sources and photo credits). A plan that is still running or failed is a 409. Reading is as open as reading the trip itself.

- **Engine:** the HTML template [backend/app/templates/trip_pdf.html](backend/app/templates/trip_pdf.html) is rendered by xhtml2pdf, a pure-Python engine, so the Docker image needs no browser and no native libraries. WeasyPrint was tried first and dropped: it needs Pango, which is not installable everywhere (it failed to import on the Windows dev machine). The cost: xhtml2pdf supports a CSS subset (the look is plainer) and the built-in font covers Latin text only, so a city name in another script prints as boxes.
- **Maps:** [backend/app/services/staticmap.py](backend/app/services/staticmap.py) stitches OpenStreetMap tiles with Pillow and draws the day's route and numbered stops. The tile server's usage policy is followed (identifying `HTTP_USER_AGENT`, attribution on the image and in the credits), and a fetch happens only when a PDF is rendered, not on every download. A tile that cannot be loaded leaves a blank background; the route and markers still print.
- **Photos:** fetched once per render, shrunk and embedded. A photo that cannot be loaded is left out together with its credit.
- **Cache:** one PDF per trip in the `pdfs` collection, keyed by the plan `rev` (bumped by every edit and undo) and a template version. An unchanged plan is a lookup (`X-PDF-Cache: hit`) and answers `If-None-Match` with 304; an edit makes the next download re-render. Simultaneous first downloads render once.
- Limits: tiles and photos are fetched sequentially per render in parallel batches, so a first download of a long trip takes a few seconds; very long unbroken words in AI text can overflow a column.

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
