// Acceptance item 5, on a staging deploy where FORECAST_FIXTURE=rain (canned wet forecast).
//   STAGING_WEB=https://staging-site STAGING_API=https://staging-api \
//     npx playwright test -c playwright.acceptance.config.js staging
import { expect, test } from "@playwright/test";
import fs from "node:fs";

const WEB = process.env.STAGING_WEB;
const API = process.env.STAGING_API;
const OUT = "acceptance-out";
fs.mkdirSync(OUT, { recursive: true });
test.skip(!WEB || !API, "set STAGING_WEB and STAGING_API");

const iso = (n) => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);

test("5. rain swap banner appears and the swapped plan still passes validation", async ({ page }) => {
  await page.goto(`${WEB}/`);
  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");
  await page.getByRole("option", { name: /Jaipur, RJ, India/ }).click();
  await page.getByLabel("Start date").fill(iso(3)); // inside the 16-day forecast window
  await page.getByLabel("End date").fill(iso(5));
  // outdoor interests: parks and viewpoints are "outdoor"; forts and temples are "mixed", which
  // the check deliberately leaves alone
  for (const label of ["History", "Food"]) await page.getByRole("button", { name: label, exact: true }).click();
  for (const label of ["Nature", "Viewpoints"]) await page.getByRole("button", { name: label, exact: true }).click();
  await page.getByRole("button", { name: "Plan my trip" }).click();
  await expect(page).toHaveURL(/\/trips\/[0-9a-f]+\/generating/);
  const id = page.url().match(/trips\/([0-9a-f]+)/)[1];
  await expect(page).toHaveURL(new RegExp(`/trips/${id}$`), { timeout: 600000 });

  const banner = page.getByLabel("Weather swap");
  await expect(banner).toBeVisible({ timeout: 120000 });
  await page.screenshot({ path: `${OUT}/5a-banner.png`, fullPage: true });
  const bannerText = await banner.innerText();
  const get = () => page.evaluate(async ([api, id]) => (await fetch(`${api}/api/trips/${id}`, { credentials: "include" })).json(), [API, id]);
  const before = await get();
  expect(before.weather.status).toBe("proposal");
  expect(before.version_count, "the check changes nothing by itself").toBe(0);

  await page.getByRole("button", { name: /Accept swap/ }).click();
  await expect(page.getByText("Plan updated.")).toBeVisible({ timeout: 180000 });
  await page.waitForTimeout(2000);
  await page.screenshot({ path: `${OUT}/5b-after-swap.png`, fullPage: true });
  const after = await get();
  const stops = (t) => t.result.days.flatMap((d) => d.stops.map((s) => s.place_id));
  fs.writeFileSync(
    `${OUT}/5-evidence.json`,
    JSON.stringify(
      {
        id,
        bannerText,
        proposal: before.weather.proposal,
        weatherBefore: before.weather.status,
        weatherAfter: after.weather?.status,
        versionAfter: after.version_count,
        planChanged: JSON.stringify(stops(before)) !== JSON.stringify(stops(after)),
        checksBefore: before.result.checks,
        checksAfter: after.result.checks,
      },
      null,
      2,
    ),
  );
  expect(JSON.stringify(stops(after))).not.toBe(JSON.stringify(stops(before)));
  expect(after.version_count).toBe(1);
  expect(after.result.checks.failed).toBe(0);
});
