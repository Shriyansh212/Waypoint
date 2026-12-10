import { defineConfig, devices } from "@playwright/test";

// Phase 11b acceptance: drives the real deployment like a traveller would. It CREATES trips
// (each costs one generation of the daily allowance, and LLM spend), so it is run by hand:
//   E2E_BASE_URL=https://<frontend> E2E_CHANNEL=msedge npx playwright test -c playwright.acceptance.config.js
// Evidence (screenshots, response excerpts) goes to acceptance-out/.
const baseURL = process.env.E2E_BASE_URL;
if (!baseURL) throw new Error("Set E2E_BASE_URL to the deployed frontend address.");

export default defineConfig({
  testDir: "./e2e/acceptance",
  outputDir: "./acceptance-out/traces",
  timeout: 15 * 60 * 1000,
  expect: { timeout: 30000 },
  workers: 1,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: baseURL.replace(/\/+$/, ""),
    trace: "retain-on-failure",
    viewport: { width: 1360, height: 900 },
    ...devices["Desktop Chrome"],
    channel: process.env.E2E_CHANNEL || undefined,
  },
});
