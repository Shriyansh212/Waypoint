import { defineConfig, devices } from "@playwright/test";

// The mocked suite: the built app served locally, every backend call answered by e2e/support.js.
// Runs in CI. Locally, E2E_CHANNEL=msedge (or chrome) uses an installed browser instead of
// downloading Chromium.
export default defineConfig({
  testDir: "./e2e/mocked",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: "http://127.0.0.1:4173",
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
    channel: process.env.E2E_CHANNEL || undefined,
  },
  webServer: {
    command: "npm run build && npx vite preview --host 127.0.0.1 --port 4173 --strictPort",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: !process.env.CI,
    timeout: 120000,
  },
});
