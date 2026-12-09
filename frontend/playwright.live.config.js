import { defineConfig, devices } from "@playwright/test";

// Read-only checks against a deployed site. Run after every deploy:
//   E2E_BASE_URL=https://your-app.vercel.app npm run e2e:live
// It never creates a trip, so it costs nothing and changes no data.
const baseURL = process.env.E2E_BASE_URL;
if (!baseURL) throw new Error("Set E2E_BASE_URL to the deployed frontend address.");

export default defineConfig({
  testDir: "./e2e/live",
  // A sleeping Render instance needs up to a minute to wake: the first backend check waits.
  timeout: 150000,
  expect: { timeout: 20000 },
  retries: 1,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: baseURL.replace(/\/+$/, ""),
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
    channel: process.env.E2E_CHANNEL || undefined,
  },
});
