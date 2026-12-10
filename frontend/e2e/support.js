// Shared helpers. The "recorded" fixtures in e2e/fixtures/ are real backend responses saved with
// curl from a locally running API (trip.json, events.sse, chat.sse, cities.json), so the mocked
// tests exercise the same shapes the live backend produces. Re-record them if an API shape
// changes: see e2e/README.md.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const fixture = (name) => readFileSync(join(here, "fixtures", name), "utf8");

export const TRIP_ID = JSON.parse(fixture("trip.json")).id;
export const MULTI_TRIP_ID = JSON.parse(fixture("multi-trip.json")).id;
export const SHARE_ID = "e2eShareId01";
export const trip = () => JSON.parse(fixture("trip.json"));

/** The public view behind a share link: the plan only, as GET /api/shared/{id} returns it. */
export const sharedTrip = () => {
  const { status, request, result } = trip();
  const { attempts, geoapify_credits, ...publicResult } = result; // eslint-disable-line no-unused-vars
  const { destination, start_date, end_date, interests, pace, budget, must_do, travellers } =
    request;
  return {
    status,
    request: { destination, start_date, end_date, interests, pace, budget, must_do, travellers },
    result: publicResult,
  };
};

const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);
const json = (body, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});
const sse = (body) => ({
  status: 200,
  headers: { "cache-control": "no-cache" },
  contentType: "text/event-stream",
  body,
});

/** Anonymous by default: no user, two plans a day (like the server's defaults for visitors). */
export const ANON_ME = () => ({
  user: null,
  quota: { limit: 2, used: 0, remaining: 2, resets_at: "2099-01-01T00:00:00Z" },
  sign_in: true,
});
export const ALICE = { id: "u1", email: "alice@example.com", name: "Alice" };
export const signedInMe = (remaining = 4) => ({
  user: ALICE,
  quota: { limit: 5, used: 5 - remaining, remaining, resets_at: "2099-01-01T00:00:00Z" },
  sign_in: true,
});

/** Google's sign-in script, replaced by a stub that renders a button handing back a fake
 *  credential: the tests never load anything from google.com. */
export async function stubGoogle(page) {
  await page.route(/accounts\.google\.com\/gsi\/client/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/javascript",
      body: `window.google = { accounts: { id: {
        initialize(config) { window.__gsi = config; },
        renderButton(el) {
          const b = document.createElement("button");
          b.textContent = "Sign in with Google";
          b.onclick = () => window.__gsi.callback({ credential: "cred-1" });
          el.appendChild(b);
        },
      } } };`,
    }),
  );
}

/** Never hit OpenStreetMap or Wikimedia from a test: tiles and photos become a 1px image. */
export async function stubImages(page) {
  const png = (route) => route.fulfill({ status: 200, contentType: "image/png", body: PNG });
  await page.route(/tile\.openstreetmap\.org/, png);
  await page.route(/(upload|thumb)\.wikimedia\.org/, png);
}

/**
 * A complete fake backend. Anything under /api or /health that is not mocked here fails the
 * test, so an unexpected call can never reach a real server.
 */
export async function mockBackend(page, { calls = [], bodies = [], multi = false } = {}) {
  const id = multi ? MULTI_TRIP_ID : TRIP_ID;
  const tripFile = multi ? "multi-trip.json" : "trip.json";
  const eventsFile = multi ? "multi-events.sse" : "events.sse";
  await stubImages(page);
  await stubGoogle(page);
  await page.route(/\/(health|api\/)/, async (route) => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    const method = req.method();
    calls.push(`${method} ${pathname}`);

    if (pathname === "/health") return route.fulfill(json({ status: "ok", db: "connected" }));
    if (pathname === "/api/me") return route.fulfill(json(ANON_ME()));
    if (pathname === "/api/auth/config") return route.fulfill(json({ google_client_id: "test-client" }));
    if (pathname === "/api/places/cities") {
      const q = (new URL(req.url()).searchParams.get("q") ?? "").toLowerCase();
      const file = q.includes("agra") ? "cities-agra.json" : q.includes("delhi") ? "cities-delhi.json" : "cities.json";
      return route.fulfill({ status: 200, contentType: "application/json", body: fixture(file) });
    }
    if (pathname === "/api/places/search") return route.fulfill(json([]));
    if (pathname === "/api/trips" && method === "POST") {
      bodies.push(req.postDataJSON());
      return route.fulfill(json({ id }, 202));
    }
    if (pathname === `/api/trips/${id}/events`) return route.fulfill(sse(fixture(eventsFile)));
    if (pathname === `/api/trips/${id}` && method === "GET")
      // the recorded response predates accounts: serve it as its owner would see it
      return route.fulfill(
        json({ ...JSON.parse(fixture(tripFile)), can_edit: true, can_share: true, owned: true }),
      );
    if (pathname === `/api/trips/${TRIP_ID}/share` && method === "POST")
      return route.fulfill(json({ share_id: SHARE_ID }));
    if (pathname === `/api/trips/${TRIP_ID}/chat` && method === "POST")
      return route.fulfill(sse(fixture("chat.sse")));
    if (pathname === `/api/shared/${SHARE_ID}`) return route.fulfill(json(sharedTrip()));
    return route.fulfill(json({ detail: `unmocked: ${method} ${pathname}` }, 599));
  });
}

/** Fail the test on any uncaught page error: a crash is what these smoke tests exist to catch. */
export function failOnPageErrors(page, errors) {
  page.on("pageerror", (e) => errors.push(e.message));
}

export const isoDaysFromNow = (n) => {
  const d = new Date(Date.now() + n * 86400000);
  return d.toISOString().slice(0, 10);
};
