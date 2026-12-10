// Accounts against a mocked backend: Google sign-in (the Google script is a stub), the daily
// allowance in the header and on the new-trip page, My trips, and what someone sees on a trip they
// may not change. Ownership itself is enforced and tested by the backend; these check that the
// pages send the right things and present the answers.
import { expect, test } from "@playwright/test";
import {
  ANON_ME,
  failOnPageErrors,
  mockBackend,
  signedInMe,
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

/** /api/me and the auth endpoints, from a small state: `state.me` is what the server says. */
async function mockAccounts(page, state) {
  await mockBackend(page);
  state.requests = [];
  await page.route(/\/api\/(me|auth)/, async (route) => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    state.requests.push({
      method: req.method(),
      path: pathname,
      csrf: req.headers()["x-waypoint"],
      body: req.method() === "POST" ? req.postData() : null,
    });
    if (pathname === "/api/me") return route.fulfill(json(state.me));
    if (pathname === "/api/me/trips") {
      return state.me.user
        ? route.fulfill(json(state.trips ?? []))
        : route.fulfill(json({ detail: "Sign in to see your trips." }, 401));
    }
    if (pathname === "/api/auth/google") {
      state.me = signedInMe();
      return route.fulfill(json(state.me));
    }
    if (pathname === "/api/auth/logout") {
      state.me = ANON_ME();
      return route.fulfill({ status: 204 });
    }
    return route.fallback();
  });
}

test("signing in with Google starts a session and shows who you are", async ({ page }) => {
  const state = { me: ANON_ME() };
  await mockAccounts(page, state);
  await page.goto("/");

  await expect(page.getByTestId("quota")).toHaveText("2 of 2 plans left today");
  await page.getByRole("button", { name: "Sign in with Google" }).click();

  await expect(page.getByText("Alice", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "My trips" })).toBeVisible();
  await expect(page.getByTestId("quota")).toHaveText("4 of 5 plans left today");
  const login = state.requests.find((r) => r.path === "/api/auth/google");
  expect(JSON.parse(login.body)).toEqual({ credential: "cred-1" }); // only Google's token is sent
  expect(login.csrf).toBe("1"); // writes carry the custom header
});

test("signing out returns to anonymous browsing", async ({ page }) => {
  const state = { me: signedInMe() };
  await mockAccounts(page, state);
  await page.goto("/");
  await page.getByRole("button", { name: "Sign out" }).click();

  await expect(page.getByRole("button", { name: "Sign in with Google" })).toBeVisible();
  await expect(page.getByRole("link", { name: "My trips" })).toHaveCount(0);
  expect(state.requests.find((r) => r.path === "/api/auth/logout").csrf).toBe("1");
});

test("My trips lists the signed-in user's trips and asks others to sign in", async ({ page }) => {
  const state = {
    me: signedInMe(),
    trips: [
      {
        id: TRIP_ID,
        status: "complete",
        destination: "Jaipur",
        start_date: "2026-12-07",
        end_date: "2026-12-08",
        created_at: "2026-12-01T10:00:00Z",
        group_id: null,
      },
      {
        id: "t2",
        status: "complete",
        destination: "Agra",
        start_date: "2027-01-10",
        end_date: "2027-01-12",
        created_at: "2026-11-01T10:00:00Z",
        group_id: "g1",
      },
    ],
  };
  await mockAccounts(page, state);
  await page.goto("/my-trips");

  const list = page.getByRole("list", { name: "Your trips" });
  await expect(list.getByRole("listitem")).toHaveCount(2);
  await expect(list.getByRole("link").first()).toHaveAttribute("href", `/trips/${TRIP_ID}`);
  await expect(list.getByText("Group")).toBeVisible();

  state.me = ANON_ME();
  await page.reload();
  await expect(page.getByText("Sign in to see your trips")).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign in with Google" })).toHaveCount(2); // card + header
});

test("the new-trip page shows the allowance and stops when it is used up", async ({ page }) => {
  const state = { me: signedInMe(1) };
  await mockAccounts(page, state);
  await page.goto("/");
  await expect(page.getByTestId("plans-left")).toHaveText("1 of 5 plans left today");
  await expect(page.getByRole("button", { name: "Plan my trip" })).toBeEnabled();

  state.me = signedInMe(0);
  await page.reload();
  await expect(page.getByTestId("plans-left")).toContainText("No plans left today");
  await expect(page.getByTestId("plans-left")).toContainText("reset at midnight UTC");
  await expect(page.getByRole("button", { name: "Plan my trip" })).toBeDisabled();
});

const VIEWED = (over = {}) => ({
  ...trip(),
  editable: true,
  can_edit: false,
  can_share: false,
  owned: true,
  version_count: 0,
  pins: {},
  ...over,
});

test("someone who may not change a trip can read it but gets no edit or share controls", async ({
  page,
}) => {
  await mockAccounts(page, { me: ANON_ME() });
  await page.route(`**/api/trips/${TRIP_ID}`, (route) =>
    route.request().method() === "GET" ? route.fulfill(json(VIEWED())) : route.fallback(),
  );
  const writes = [];
  await page.route(/\/api\/trips\/.*\/(items|undo|share|weather)/, (route) => {
    writes.push(route.request().method());
    return route.fulfill(json({ detail: "no" }, 403));
  });
  await page.goto(`/trips/${TRIP_ID}`);

  await expect(page.getByRole("status").filter({ hasText: "Sign in as its owner" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByRole("button", { name: /Share/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Edit/ })).toHaveCount(0);
  expect(writes).toEqual([]); // not even the forecast check, which writes
});

test("a signed-in visitor can claim a trip that has no owner", async ({ page }) => {
  const state = { me: signedInMe() };
  await mockAccounts(page, state);
  let claimed = false;
  await page.route(`**/api/trips/${TRIP_ID}`, (route) =>
    route.request().method() === "GET"
      ? route.fulfill(
          json(
            claimed
              ? VIEWED({ can_edit: true, can_share: true })
              : VIEWED({ owned: false }),
          ),
        )
      : route.fallback(),
  );
  await page.route(`**/api/trips/${TRIP_ID}/claim`, (route) => {
    claimed = true;
    return route.fulfill(json(VIEWED({ can_edit: true, can_share: true })));
  });
  await page.route(/\/api\/trips\/.*\/weather/, (route) =>
    route.fulfill(json(VIEWED({ can_edit: true, can_share: true }))),
  );
  await page.goto(`/trips/${TRIP_ID}`);

  await expect(page.getByText("no owner yet")).toBeVisible();
  await page.getByRole("button", { name: "Claim this trip" }).click();
  await expect(page.getByText("no owner yet")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Share/ }).first()).toBeVisible();
});
