// Phase 11a: every API the pages call fails in turn (HTTP 500, 429, no network). The traveller
// must always see a plain message and a way forward, never a spinner that never ends or a page
// that crashes. The mocked backend (support.js) is served first; each test then overrides one
// endpoint, because Playwright runs the most recently registered route first.
import { expect, test } from "@playwright/test";
import {
  failOnPageErrors,
  isoDaysFromNow,
  mockBackend,
  SHARE_ID,
  TRIP_ID,
  trip,
} from "../support.js";

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  failOnPageErrors(page, errors);
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

const json = (body, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});
const serverError = { status: 500, contentType: "text/plain", body: "Internal Server Error" };

/** Replace what one endpoint answers. `answer` may be an object, or a function of the request. */
async function override(page, matcher, answer) {
  await page.route(matcher, (route) =>
    route.fulfill(typeof answer === "function" ? answer(route.request()) : answer),
  );
}

async function fillAndSubmit(page) {
  await page.goto("/");
  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");
  await page.getByRole("option", { name: /Jaipur, RJ, India/ }).click();
  await page.getByLabel("Start date").fill(isoDaysFromNow(30));
  await page.getByLabel("End date").fill(isoDaysFromNow(32));
  await page.getByRole("button", { name: "Plan my trip" }).click();
}

/** Move the fake clock forward in small steps, giving the page real time to answer in between
 *  (a retry is only scheduled after the previous request has failed). */
async function advance(page, totalMs, step = 2000) {
  for (let spent = 0; spent < totalMs; spent += step) {
    await page.clock.runFor(step);
    await page.waitForTimeout(60);
  }
}

// ---- planning a trip ----------------------------------------------------------------------

test("a server error when starting a trip is shown and the form can be submitted again", async ({
  page,
}) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === "/api/trips", serverError);
  await fillAndSubmit(page);

  await expect(page.getByText(/server returned an error \(500\)/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Plan my trip" })).toBeEnabled();
});

test("hitting the daily limit says when it comes back", async ({ page }) => {
  await mockBackend(page);
  await override(
    page,
    (u) => u.pathname === "/api/trips",
    json({ detail: "You have used today's trip plans. They come back at 00:00 UTC." }, 429),
  );
  await fillAndSubmit(page);

  await expect(page.getByText(/used today's trip plans/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Plan my trip" })).toBeEnabled();
});

test("no network when starting a trip is a message, not a frozen button", async ({ page }) => {
  await mockBackend(page);
  await page.route(
    (u) => u.pathname === "/api/trips",
    (route) => route.abort("connectionrefused"),
  );
  await fillAndSubmit(page);

  await expect(page.getByText(/Cannot reach the server/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Plan my trip" })).toBeEnabled();
});

test("the city search failing leaves the form usable and says what happened", async ({ page }) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === "/api/places/cities", serverError);
  await page.goto("/");
  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");

  await expect(page.getByText("Search is unavailable right now. Try again in a moment.")).toBeVisible();
  await expect(page.getByLabel("Start date")).toBeEnabled(); // the rest of the form still works
});

test("the account lookup failing does not stop the page: the visitor is simply anonymous", async ({
  page,
}) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === "/api/me", serverError);
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Plan a trip" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Destination" })).toBeVisible();
});

// ---- watching a trip being planned ----------------------------------------------------------

const sse = (...events) => ({
  status: 200,
  contentType: "text/event-stream",
  body: events.join(""),
});
const progress = (seq, node, phase, message) =>
  `id: ${seq}\nevent: progress\ndata: ${JSON.stringify({ seq, node, phase, message, at: "2026-12-10T10:00:00Z" })}\n\n`;
const end = (status) => `event: end\ndata: ${JSON.stringify({ status })}\n\n`;

test("a plan that failed shows the reason it gave and a way to start over", async ({ page }) => {
  await mockBackend(page);
  await override(
    page,
    (u) => u.pathname === `/api/trips/${TRIP_ID}/events`,
    sse(
      progress(1, "find_places", "start", "Finding places"),
      progress(
        2,
        "find_places",
        "error",
        "We could not reach the places and map search service. Please try again in a few minutes.",
      ),
      end("failed"),
    ),
  );
  await page.goto(`/trips/${TRIP_ID}/generating`);

  await expect(page.getByRole("heading", { name: "We could not plan this trip" })).toBeVisible();
  await expect(page.getByText(/could not reach the places and map search service/).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Try again" })).toBeVisible();
});

test("progress that cannot be read for a long time says so instead of waiting forever", async ({
  page,
}) => {
  await mockBackend(page);
  await page.clock.install();
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}/events`, serverError);
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}`, serverError);
  await page.goto(`/trips/${TRIP_ID}/generating`);

  await expect(page.getByText(/Reconnecting/)).toBeVisible();
  await advance(page, 60_000);
  await expect(page.getByText(/cannot reach the server|can't reach the server/i)).toBeVisible();
  await expect(page.getByRole("button", { name: "Reload" })).toBeVisible();
});

test("a stream that drops while the plan finishes still ends on the itinerary", async ({
  page,
}) => {
  await mockBackend(page);
  await page.clock.install();
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}/events`, serverError);
  // the stream is down, but the trip document says it is done: polling finds that out
  await page.goto(`/trips/${TRIP_ID}/generating`);
  await advance(page, 10_000);

  await expect(page).toHaveURL(new RegExp(`/trips/${TRIP_ID}$`));
});

test("a stream that stays open but silent cannot strand the page once the plan is done", async ({
  page,
}) => {
  await mockBackend(page);
  // seen live: a proxy held the event stream open and delivered nothing, with no error to react to
  await page.addInitScript(() => {
    window.EventSource = class {
      constructor() {
        setTimeout(() => this.onopen?.(), 0);
      }
      addEventListener() {}
      close() {}
    };
  });
  await page.clock.install();
  await page.goto(`/trips/${TRIP_ID}/generating`);
  await advance(page, 20_000);

  await expect(page).toHaveURL(new RegExp(`/trips/${TRIP_ID}$`));
});

// ---- opening a trip ---------------------------------------------------------------------------

test("a trip that cannot be loaded offers Try again, and recovers when the server does", async ({
  page,
}) => {
  await mockBackend(page);
  let down = true;
  await page.route(
    (u) => u.pathname === `/api/trips/${TRIP_ID}`,
    (route) => (down ? route.fulfill(serverError) : route.fallback()),
  );
  await page.goto(`/trips/${TRIP_ID}`);

  await expect(page.getByText("We could not load this trip")).toBeVisible();
  down = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("Constraints checked")).toBeVisible();
});

test("a trip id that does not exist says so and does not offer a pointless retry", async ({
  page,
}) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}`, json({ detail: "trip not found" }, 404));
  await page.goto(`/trips/${TRIP_ID}`);

  await expect(page.getByText("We could not find this trip")).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
});

test("a server that stays asleep or unreachable ends in an error, not an endless spinner", async ({
  page,
}) => {
  await mockBackend(page);
  await page.clock.install();
  await page.route(
    (u) => u.pathname === `/api/trips/${TRIP_ID}`,
    (route) => route.abort("connectionrefused"),
  );
  await page.goto(`/trips/${TRIP_ID}`);
  await advance(page, 120_000);

  await expect(page.getByText("We could not load this trip")).toBeVisible();
  await expect(page.getByText(/Cannot reach the server/)).toBeVisible();
});

test("a share link that is off, or that errors, explains itself", async ({ page }) => {
  await mockBackend(page);
  await override(
    page,
    (u) => u.pathname === `/api/shared/${SHARE_ID}`,
    json({ detail: "This link is not valid or has been turned off." }, 404),
  );
  await page.goto(`/s/${SHARE_ID}`);
  await expect(page.getByText("We could not find this itinerary")).toBeVisible();
  await expect(page.getByText(/turned off/)).toBeVisible();

  await override(page, (u) => u.pathname === `/api/shared/${SHARE_ID}`, serverError);
  await page.goto(`/s/${SHARE_ID}`);
  await expect(page.getByText("We could not load this itinerary")).toBeVisible();
});

// ---- using a trip -----------------------------------------------------------------------------

test("an edit that the server errors on is reported and the plan stays usable", async ({
  page,
}) => {
  await mockBackend(page);
  // a trip the caller may edit (the recorded fixture predates editing)
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}`, () =>
    json({ ...trip(), editable: true, can_edit: true, can_share: true, owned: true, version_count: 0, pins: {} }),
  );
  await page.route(
    (u) => u.pathname === `/api/trips/${TRIP_ID}/items`,
    (route) => route.fulfill(serverError),
  );
  await page.goto(`/trips/${TRIP_ID}`);
  const edit = page.getByRole("button", { name: /^Edit / }).first();
  await edit.click();
  await page.getByRole("button", { name: "Remove from plan" }).click();

  await expect(page.getByRole("alert").filter({ hasText: /error \(500\)|Something went wrong/ })).toBeVisible();
  await expect(page.getByText("Constraints checked")).toBeVisible(); // the plan is still there
});

test("the assistant failing shows the error with Try again, and the input still works", async ({
  page,
}) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}/chat`, serverError);
  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: "Ask about this trip" }).click();
  await page.getByLabel("Your question").fill("What should I see first?");
  await page.getByRole("button", { name: "Send" }).click();

  await expect(page.getByRole("alert").filter({ hasText: /error \(500\)/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await page.getByLabel("Your question").fill("another question");
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
});

test("creating a share link that fails says so", async ({ page }) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === `/api/trips/${TRIP_ID}/share`, serverError);
  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: /Share/ }).first().click();

  await expect(page.getByRole("alert").filter({ hasText: /error \(500\)/ })).toBeVisible();
});

test("My trips failing offers a retry", async ({ page }) => {
  await mockBackend(page);
  await override(page, (u) => u.pathname === "/api/me", json({ user: { id: "u1", email: "a@b.c", name: "A" }, quota: null, sign_in: true }));
  await override(page, (u) => u.pathname === "/api/me/trips", serverError);
  await page.goto("/my-trips");

  await expect(page.getByRole("alert").or(page.getByText(/could not load/i)).first()).toBeVisible();
  await expect(page.getByRole("button", { name: /Try again|Retry/ })).toBeVisible();
});
