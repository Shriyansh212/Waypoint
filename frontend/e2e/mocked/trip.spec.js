import { expect, test } from "@playwright/test";
import {
  failOnPageErrors,
  isoDaysFromNow,
  mockBackend,
  SHARE_ID,
  stubImages,
  TRIP_ID,
} from "../support.js";

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  failOnPageErrors(page, errors);
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

/** The parts of an itinerary every screen of it must show. */
async function expectItinerary(page) {
  await expect(page.getByRole("tab").first()).toBeVisible();
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible(); // timeline cards
  await expect(page.locator(".leaflet-marker-icon").first()).toBeVisible(); // map markers
  await expect(page.getByText("Constraints checked")).toBeVisible();
}

test("a seeded demo trip renders the timeline, map markers and constraints panel", async ({
  page,
}) => {
  await stubImages(page);
  // The backend must not be needed at all for a demo trip.
  await page.route(/\/api\//, (route) => route.abort("connectionrefused"));
  await page.goto("/");
  const cards = page.locator("section[aria-labelledby=demo-heading] li");
  await expect(cards).toHaveCount(3);
  await page.getByRole("link", { name: "Jaipur in 3 days" }).click();
  await expect(page).toHaveURL(/\/demo\/jaipur$/);
  await expectItinerary(page);
  await expect(page.getByText("saved example trip")).toBeVisible();
});

test("a new short trip planned against a mocked backend reaches the itinerary", async ({
  page,
}) => {
  const calls = [];
  await mockBackend(page, { calls });
  await page.goto("/");

  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");
  await page.getByRole("option", { name: /Jaipur, RJ, India/ }).click();
  await page.getByLabel("Start date").fill(isoDaysFromNow(30));
  await page.getByLabel("End date").fill(isoDaysFromNow(32));
  await page.getByRole("button", { name: "Plan my trip" }).click();

  await expect(page).toHaveURL(new RegExp(`/trips/${TRIP_ID}/generating`));
  await expect(page.getByRole("list", { name: "Planning steps" })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/trips/${TRIP_ID}$`), { timeout: 15000 });
  await expectItinerary(page);
  expect(calls).toContain("POST /api/trips");
});

test("a share link opens read-only in a fresh browser context", async ({ page, browser }) => {
  await mockBackend(page);
  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: "Share" }).click();
  const link = await page.getByLabel("Share link").inputValue();
  expect(link).toContain(`/s/${SHARE_ID}`);

  // A visitor has no cookies, no storage and no access to the owner's trip.
  const visitor = await browser.newContext();
  const v = await visitor.newPage();
  const visitorErrors = [];
  failOnPageErrors(v, visitorErrors);
  await mockBackend(v);
  await v.route(new RegExp(`/api/trips/${TRIP_ID}`), (route) =>
    route.fulfill({ status: 403, contentType: "application/json", body: '{"detail":"no"}' }),
  );
  await v.goto(new URL(link).pathname);
  await expectItinerary(v);
  await expect(v.getByText("shared itinerary")).toBeVisible();
  await expect(v.getByRole("button", { name: "Share" })).toHaveCount(0);
  await expect(v.getByRole("button", { name: "Ask about this trip" })).toHaveCount(0);
  await expect(v.getByRole("link", { name: "Change my trip" })).toHaveCount(0);
  const html = await v.content();
  expect(html).not.toContain(TRIP_ID); // the owner's trip id never reaches a visitor
  expect(visitorErrors).toEqual([]);
  await visitor.close();
});

test("the chat panel answers with a guide link and the Wikivoyage attribution", async ({
  page,
}) => {
  await mockBackend(page);
  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: "Ask about this trip" }).click();
  const panel = page.getByRole("dialog", { name: "Ask about this trip" });
  await panel.getByLabel("Your question").fill("How do I get around Jaipur? Are taxis a good option?");
  await panel.getByRole("button", { name: "Send" }).click();

  const log = panel.getByRole("log");
  await expect(log.getByText(/taxis/i).first()).toBeVisible();
  const guide = log.getByRole("link", { name: "Get around > By taxi" });
  await expect(guide).toHaveAttribute("href", /en\.wikivoyage\.org\/wiki\/Jaipur#By_taxi/);
  await expect(log.getByRole("link", { name: /Wikivoyage, CC BY-SA/ })).toBeVisible();
});

test("Download PDF points at the PDF of this trip, and of a share link", async ({ page }) => {
  await mockBackend(page);
  await page.goto(`/trips/${TRIP_ID}`);
  const own = page.getByRole("link", { name: "Download PDF" });
  await expect(own).toHaveAttribute("href", new RegExp(`/api/trips/${TRIP_ID}/pdf$`));

  await page.goto(`/s/${SHARE_ID}`);
  await expect(page.getByRole("link", { name: "Download PDF" })).toHaveAttribute(
    "href",
    new RegExp(`/api/shared/${SHARE_ID}/pdf$`),
  );
});
