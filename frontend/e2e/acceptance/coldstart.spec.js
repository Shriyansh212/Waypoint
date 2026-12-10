// Acceptance item 10: with the Render instance asleep, the demo trips show at once and open
// while the backend wakes. Run it after the API has been idle for 15+ minutes (the free plan
// sleeps then); the test records how long the wake took so a warm run is recognisable.
import { expect, test } from "@playwright/test";
import fs from "node:fs";

const OUT = "acceptance-out";
fs.mkdirSync(OUT, { recursive: true });

test("10. cold start: demo trips appear and open while the backend wakes up", async ({ page }) => {
  const t0 = Date.now();
  const health = page.waitForResponse((r) => new URL(r.url()).pathname === "/health", { timeout: 240000 });
  await page.goto("/");
  const cards = page.locator("section[aria-labelledby=demo-heading] li");
  await expect(cards).toHaveCount(3);
  const demoShownMs = Date.now() - t0;
  const bannerSeen = await page.getByText(/planner is waking up/).isVisible().catch(() => false);
  await page.screenshot({ path: `${OUT}/10a-landing-while-waking.png`, fullPage: true });

  await page.getByRole("link", { name: "Jaipur in 3 days" }).click();
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible();
  await expect(page.locator(".leaflet-marker-icon").first()).toBeVisible();
  const demoOpenMs = Date.now() - t0;
  await page.screenshot({ path: `${OUT}/10b-demo-open.png`, fullPage: true });

  await health;
  const healthMs = Date.now() - t0;
  await page.goto("/");
  await expect(page.getByText(/planner is waking up/)).toHaveCount(0, { timeout: 120000 });
  fs.writeFileSync(
    `${OUT}/10-evidence.json`,
    JSON.stringify({ demoShownMs, demoOpenMs, firstHealthAnswerMs: healthMs, bannerSeenAtFirstPaint: bannerSeen, backendWasCold: healthMs > 8000 }, null, 2),
  );
  expect(demoShownMs).toBeLessThan(8000);
});
