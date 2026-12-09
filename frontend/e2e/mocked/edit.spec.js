// Editing a finished plan against a mocked backend. The mocked PATCH/undo endpoints return the
// trip the real API would: the tests check what the page sends and how it presents the answer
// (re-checking, updated times and counts, a refused edit with a fix, undo). The solver itself is
// covered by the backend tests.
import { expect, test } from "@playwright/test";
import { failOnPageErrors, mockBackend, SHARE_ID, TRIP_ID, trip } from "../support.js";

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  failOnPageErrors(page, errors);
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

const ORIGINAL = () => ({ ...trip(), editable: true, version_count: 0, pins: {} });
const FIRST = (t) => t.result.days[0].stops[0];
const nameOf = (t, id) => t.result.shortlist.find((e) => e.place_id === id).name;

/** The trip after the first stop of day 1 moves to the end of day 2. */
function afterMove(original) {
  const t = structuredClone(original);
  const [stop] = t.result.days[0].stops.splice(0, 1);
  t.result.days[1].stops.push(stop);
  return { ...t, version_count: 1 };
}

const json = (body, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

/**
 * Serve the trip, PATCH /items and POST /undo from a small in-memory state. `answer(body, state)`
 * decides each PATCH; it may return a Promise to simulate a slow re-check.
 */
async function mockEditing(page, answer) {
  await mockBackend(page);
  const state = { current: ORIGINAL(), previous: null, patches: [], undos: 0 };
  await page.route(`**/api/trips/${TRIP_ID}`, (route) =>
    route.request().method() === "GET" ? route.fulfill(json(state.current)) : route.fallback(),
  );
  await page.route(`**/api/trips/${TRIP_ID}/items`, async (route) => {
    const body = route.request().postDataJSON();
    state.patches.push(body);
    const reply = await answer(body, state);
    if (reply.status === 200) {
      state.previous = state.current;
      state.current = reply.body;
    }
    return route.fulfill(json(reply.body, reply.status));
  });
  await page.route(`**/api/trips/${TRIP_ID}/undo`, (route) => {
    state.undos += 1;
    state.current = state.previous;
    return route.fulfill(json(state.current));
  });
  return state;
}

const slowly = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const dayTab = (page, n) => page.getByRole("tab", { name: new RegExp(`^Day ${n}\\b`) });

test("drag a stop onto another day: re-checking, then new counts, then undo", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const name = nameOf(original, stop.place_id);
  const state = await mockEditing(page, async () => {
    await slowly(400);
    return { status: 200, body: afterMove(original) };
  });

  await page.goto(`/trips/${TRIP_ID}`);
  await expect(dayTab(page, 1)).toContainText("5 stops");

  // a real pointer drag, from the card's handle onto the "Day 2" tab
  const handle = page.getByRole("button", { name: new RegExp(`^Drag ${name}`) });
  const target = await dayTab(page, 2).boundingBox();
  const from = await handle.boundingBox();
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(from.x + from.width / 2 + 10, from.y + from.height / 2 + 10, { steps: 3 });
  await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 12 });
  await page.mouse.up();

  await expect(page.getByText("Re-checking your plan…")).toBeVisible();
  await expect(page.getByText("Plan updated.")).toBeVisible();
  expect(state.patches).toEqual([{ operations: [{ op: "move", place_id: stop.place_id, day: 2 }] }]);
  await expect(dayTab(page, 1)).toContainText("4 stops");
  await expect(dayTab(page, 2)).toContainText("6 stops");

  await page.getByRole("button", { name: "Undo last change" }).click();
  await expect(page.getByText("Went back to the previous plan.")).toBeVisible();
  expect(state.undos).toBe(1);
  await expect(dayTab(page, 1)).toContainText("5 stops");
  await expect(page.getByRole("button", { name: "Undo last change" })).toHaveCount(0);
});

test("the Edit panel moves a stop to a chosen day", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const name = nameOf(original, stop.place_id);
  const state = await mockEditing(page, () => ({ status: 200, body: afterMove(original) }));

  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: `Edit ${name}` }).click();
  await page.getByLabel(`Move ${name} to day`).selectOption("2");
  await expect(page.getByText("Plan updated.")).toBeVisible();
  expect(state.patches).toEqual([{ operations: [{ op: "move", place_id: stop.place_id, day: 2 }] }]);
  await expect(dayTab(page, 2)).toContainText("6 stops");
});

test("the Edit panel pins a start time, then removes the stop", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const name = nameOf(original, stop.place_id);
  const state = await mockEditing(page, ({ operations: [op] }) => {
    if (op.op === "pin") {
      return { status: 200, body: { ...original, version_count: 1, pins: { [op.place_id]: op.time } } };
    }
    const t = structuredClone(original);
    t.result.days[0].stops.splice(0, 1);
    return { status: 200, body: { ...t, version_count: 2 } };
  });

  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: `Edit ${name}` }).click();
  await page.getByLabel(`Pin ${name} to a start time`).fill("11:30");
  await page.getByRole("button", { name: "Pin time" }).click();
  await expect(page.getByText("Pinned to 11:30 AM")).toBeVisible();
  expect(state.patches).toEqual([{ operations: [{ op: "pin", place_id: stop.place_id, time: "11:30" }] }]);

  // the card's panel stays open after a change, so the next edit is one click away
  await page.getByRole("button", { name: "Remove from plan" }).click();
  await expect(dayTab(page, 1)).toContainText("4 stops");
  expect(state.patches.at(-1)).toEqual({ operations: [{ op: "remove", place_id: stop.place_id }] });
});

test("an edit the plan cannot hold is refused with a fix that can be applied", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const name = nameOf(original, stop.place_id);
  const victim = original.result.days[1].stops[0];
  const fix = { op: "remove", place_id: victim.place_id };
  const state = await mockEditing(page, (body) =>
    body.operations.length === 1
      ? {
          status: 409,
          body: {
            rejected: true,
            detail: "There is no room for X on Tue 15 Dec.",
            problems: [
              {
                place_id: victim.place_id,
                name: "X",
                day: 2,
                message: "There is no room for X on Tue 15 Dec: opening hours, travel time and the daily stop limit leave no gap.",
              },
            ],
            violations: [],
            suggestions: [{ message: "Remove X (priority 2, the lowest on that day) and everything else fits.", operation: fix }],
          },
        }
      : { status: 200, body: afterMove(original) },
  );

  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: `Edit ${name}` }).click();
  await page.getByLabel(`Move ${name} to day`).selectOption("2");

  const alert = page.getByRole("alert");
  await expect(alert).toContainText("That change does not fit, so your plan was not changed.");
  await expect(alert).toContainText("There is no room for X");
  await expect(dayTab(page, 1)).toContainText("5 stops"); // nothing changed on screen either
  await expect(page.getByRole("button", { name: "Undo last change" })).toHaveCount(0);

  await alert.getByRole("button", { name: "Apply this fix and my change" }).click();
  await expect(page.getByText("Plan updated.")).toBeVisible();
  // the fix is sent together with the original edit, as one atomic change
  expect(state.patches.at(-1).operations).toEqual([
    fix,
    { op: "move", place_id: stop.place_id, day: 2 },
  ]);
});

test("a read-only view and a trip that cannot be edited show no edit controls", async ({ page }) => {
  await mockBackend(page);
  await page.goto(`/s/${SHARE_ID}`);
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /^Edit / })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Drag / })).toHaveCount(0);

  // the owner's view of a trip planned before editing existed (no `editable` flag)
  await page.goto(`/trips/${TRIP_ID}`);
  await expect(page.locator("li[id^='stop-']").first()).toBeVisible();
  await expect(page.getByRole("button", { name: /^Edit / })).toHaveCount(0);
});
