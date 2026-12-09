import { expect, test } from "@playwright/test";

// Read-only checks against the real deployment: no trip is created, nothing is written.

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

test("the landing page loads and lists the three demo trips", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Plan a trip" })).toBeVisible();
  await expect(page.locator("section[aria-labelledby=demo-heading] li")).toHaveCount(3);
});

test("a demo trip renders the timeline, map markers and constraints panel", async ({ page }) => {
  await page.goto("/demo/jaipur");
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible();
  await expect(page.locator(".leaflet-marker-icon").first()).toBeVisible();
  await expect(page.getByText("Constraints checked")).toBeVisible();
  await expect(page.getByRole("button", { name: "Share" })).toHaveCount(0);
});

test("the backend is awake, healthy and allows this site (CORS)", async ({ page, baseURL }) => {
  const healthResponse = page.waitForResponse((r) => new URL(r.url()).pathname === "/health", {
    timeout: 20000,
  });
  await page.goto("/");
  const res = await healthResponse;
  expect(new URL(res.url()).origin, "the frontend must call the API host, not itself").not.toBe(
    new URL(baseURL).origin,
  );
  // A cold Render instance fails the first ping; the page keeps polling and clears its banner.
  await expect(page.getByText("planner is waking up")).toHaveCount(0, { timeout: 120000 });
  await expect(page.getByText("planner is not answering")).toHaveCount(0);

  const api = new URL(res.url()).origin;
  const health = await page.evaluate(async (url) => (await fetch(`${url}/health`)).json(), api);
  expect(health).toEqual({ status: "ok", db: "connected" });
});

test("destination search reaches the backend through the browser", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");
  await expect(page.getByRole("option").first()).toBeVisible({ timeout: 90000 });
});

test("an unknown share link shows a friendly not-found, not a crash", async ({ page }) => {
  await page.goto("/s/definitely-not-a-real-link");
  await expect(page.getByText("We could not find this itinerary")).toBeVisible({ timeout: 90000 });
});
