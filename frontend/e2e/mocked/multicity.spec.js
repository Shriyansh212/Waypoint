import { expect, test } from "@playwright/test";
import { failOnPageErrors, isoDaysFromNow, mockBackend, MULTI_TRIP_ID } from "../support.js";

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  failOnPageErrors(page, errors);
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

const rows = (page) => page.locator("ol[aria-label='Cities in travel order'] > li");
const cityOrder = (page) =>
  rows(page).evaluateAll((lis) => lis.map((li) => li.querySelector("input[role=combobox]").value));

async function pickCity(page, index, text, optionName) {
  await page.getByRole("combobox", { name: `City ${index}` }).fill(text);
  await page.getByRole("option", { name: optionName }).click();
}

test("cities are added, dragged into order, and sent in that order", async ({ page }) => {
  const bodies = [];
  await mockBackend(page, { bodies, multi: true });
  await page.goto("/");
  await page.getByLabel("Visit more than one city").check();

  await pickCity(page, 1, "Jaipur", /Jaipur, RJ, India/);
  await pickCity(page, 2, "Agra", /Agra, UP, India/);
  await page.getByRole("button", { name: "+ Add a city" }).click();
  await pickCity(page, 3, "Delhi", /New Delhi/);
  expect(await cityOrder(page)).toEqual(["Jaipur", "Agra", "New Delhi"]);

  // keyboard / touch way: the arrow buttons
  await page.getByRole("button", { name: "Move city 3 up" }).click();
  expect(await cityOrder(page)).toEqual(["Jaipur", "New Delhi", "Agra"]);

  // mouse way: drag the first city's handle onto the last row
  await page.getByRole("img", { name: "Drag to reorder city 1" }).dragTo(rows(page).nth(2));
  expect(await cityOrder(page)).toEqual(["New Delhi", "Agra", "Jaipur"]);

  // each row keeps its own nights while it moves
  await rows(page).nth(0).getByLabel("Nights").fill("1");
  await rows(page).nth(1).getByLabel("Nights").fill("3");
  await rows(page).nth(2).getByLabel("Nights").fill("2");
  await page.getByLabel("Start date").fill(isoDaysFromNow(30));
  await expect(page.getByText(/Ends .* · 7 days/)).toBeVisible();

  await page.getByRole("button", { name: "Plan my trip" }).click();
  await expect(page).toHaveURL(new RegExp(`/trips/${MULTI_TRIP_ID}/generating`));
  expect(bodies).toHaveLength(1);
  const body = bodies[0];
  expect(body.legs).toEqual([
    { city: "New Delhi, DL, India", nights: 1 },
    { city: "Agra, UP, India", nights: 3 },
    { city: "Jaipur, RJ, India", nights: 2 },
  ]);
  expect(body.destination).toBeUndefined(); // the cities are the destination
  expect(body.end_date).toBeUndefined(); // derived by the server from the nights

  // one step list per city, planned side by side, plus the travel between them
  await expect(page.getByRole("heading", { name: "Travel between cities" })).toBeVisible();
  for (const city of ["Jaipur", "Agra", "New Delhi"]) {
    await expect(page.getByRole("heading", { name: city, exact: true })).toBeVisible();
  }
  await expect(page).toHaveURL(new RegExp(`/trips/${MULTI_TRIP_ID}$`), { timeout: 15000 });
  await expect(page.getByRole("tablist", { name: "Cities" })).toBeVisible();
});

test("an unfinished city list is rejected before anything is sent", async ({ page }) => {
  const bodies = [];
  await mockBackend(page, { bodies, multi: true });
  await page.goto("/");
  await page.getByLabel("Visit more than one city").check();
  await pickCity(page, 1, "Jaipur", /Jaipur, RJ, India/);
  await page.getByLabel("Start date").fill(isoDaysFromNow(30));
  await page.getByRole("button", { name: "Plan my trip" }).click();
  await expect(page.getByText("Pick a city from the list.")).toBeVisible();
  expect(bodies).toHaveLength(0);
});

test("the itinerary has a tab per city and a travel day with options and estimates", async ({
  page,
}) => {
  await mockBackend(page, { multi: true });
  await page.goto(`/trips/${MULTI_TRIP_ID}`);

  const cities = page.getByRole("tablist", { name: "Cities" }).getByRole("tab");
  await expect(cities).toHaveText(["Jaipur", "Agra", "New Delhi"]);

  // the last day in Jaipur ends with the journey to Agra
  const days = page.getByRole("tablist", { name: "Days" }).getByRole("tab");
  await days.last().click();
  const travel = page.getByRole("region", { name: "Travel from Jaipur to Agra" });
  await expect(travel).toBeVisible();
  await expect(travel.getByText("By road")).toBeVisible();
  await expect(travel.getByText("measured", { exact: true })).toBeVisible();
  await expect(travel.getByText("By train")).toBeVisible();
  await expect(travel.getByText("estimate", { exact: true })).toBeVisible(); // rail is labelled an estimate
  await expect(travel.getByRole("link", { name: /Search trains for 2027-02-11/ })).toHaveAttribute(
    "href",
    /train\+from\+Jaipur\+to\+Agra\+on\+2027-02-11/,
  );
  await expect(travel.getByRole("link", { name: "Google Maps directions" })).toBeVisible();

  // the same journey opens the next city's first day, which is numbered as a trip day
  await cities.nth(1).click();
  await expect(days.first()).toContainText("Day 3");
  await expect(page.getByRole("region", { name: "Travel from Jaipur to Agra" })).toBeVisible();
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible(); // the free afternoon is used
  await expect(page.locator(".leaflet-marker-icon").first()).toBeVisible();

  await expect(page.getByText("Nothing is planned while you travel between cities")).toBeVisible();
  await expect(page.getByText("Constraints checked")).toBeVisible();
});

test("a travel day with no stops says why there is no sightseeing", async ({ page }) => {
  await mockBackend(page, { multi: true });
  await page.goto(`/trips/${MULTI_TRIP_ID}`);

  // Jaipur's last day starts the journey to Agra at 9:00, so the morning is taken by getting there
  const days = page.getByRole("tablist", { name: "Days" }).getByRole("tab");
  await days.last().click();
  await expect(page.getByRole("heading", { name: "No sightseeing on this travel day" })).toBeVisible();
  await expect(page.getByText(/You leave Jaipur around 9:00 AM/)).toBeVisible();
  await expect(page.getByText(/so none is planned/)).toBeVisible();
});
