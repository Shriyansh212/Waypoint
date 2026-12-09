# End-to-end smoke tests

| Suite | Command | Backend | Runs |
|---|---|---|---|
| Mocked | `npm run e2e` | answered from `fixtures/` | every push (CI job `e2e`) |
| Live, read-only | `E2E_BASE_URL=https://<frontend> npm run e2e:live` | the real deployment | after each deploy |

First time: `npx playwright install chromium`. To use a browser you already have, set
`E2E_CHANNEL=msedge` (or `chrome`).

## Mocked
`playwright.config.js` builds the app and serves it with `vite preview`. `support.js` answers
every `/api` and `/health` call from `fixtures/` and fails any call it does not know, and
replaces map tiles and Wikimedia photos with a 1px image, so nothing leaves the machine.

The fixtures are real responses, recorded from a local backend (trip `4ff6...` planned for
Jaipur). Re-record them if an API shape changes:

```
curl localhost:8000/api/trips/<id>               > fixtures/trip.json
curl localhost:8000/api/trips/<id>/events        > fixtures/events.sse
curl "localhost:8000/api/places/cities?q=jaipur" > fixtures/cities.json
curl -X POST localhost:8000/api/trips/<id>/chat -H "Content-Type: application/json" \
     -d '{"message":"How do I get around Jaipur? Are taxis a good option?","history":[]}' > fixtures/chat.sse
```

## Live
`playwright.live.config.js` only reads: landing page, a demo trip, backend health and CORS
(it waits up to two minutes for a sleeping Render instance), destination search, and an
unknown share link. It never creates a trip. The `E2E (live)` workflow runs it when Vercel
reports a successful Production deployment (set the `LIVE_URL` repository variable) and on
demand. Render has no GitHub trigger: after a backend-only deploy, run the workflow by hand or
`npm run e2e:live`.
