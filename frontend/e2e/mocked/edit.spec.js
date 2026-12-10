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

const ORIGINAL = () => ({
  ...trip(),
  editable: true,
  can_edit: true,
  can_share: true,
  version_count: 0,
  pins: {},
});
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
  // Photo-less stops now carry a category banner, so the card runs taller: give the drag room.
  await page.setViewportSize({ width: 1280, height: 1200 });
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

// ---- the chat assistant proposes, the traveller applies ----------------------------------------

const sseEvent = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A chat answer that carries a proposal, as POST /chat streams it. */
function proposalAnswer(operations, lines) {
  return (
    sseEvent("tool", { name: "modify_plan", label: "Checking the change against your plan" }) +
    sseEvent("delta", { text: "I can do that. Press Apply to confirm." }) +
    sseEvent("proposal", {
      operations,
      lines,
      preview: {
        changes: ["Day 2 (Tue 15 Dec): 09:03 first stop, 10:10 second stop"],
        checks_passed: 20,
        checks_total: 20,
        errors: [],
        warnings: [],
      },
    }) +
    sseEvent("sources", { sources: [], attribution: null, attribution_url: null }) +
    sseEvent("done", {})
  );
}

async function openChat(page, answer, question) {
  await page.route(`**/api/trips/${TRIP_ID}/chat`, (route) =>
    route.fulfill({
      status: 200,
      headers: { "cache-control": "no-cache" },
      contentType: "text/event-stream",
      body: answer,
    }),
  );
  await page.goto(`/trips/${TRIP_ID}`);
  await page.getByRole("button", { name: "Ask about this trip" }).click();
  const panel = page.getByRole("dialog", { name: "Ask about this trip" });
  await panel.getByLabel("Your question").fill(question);
  await panel.getByRole("button", { name: "Send" }).click();
  return panel;
}

test("a proposal from the assistant changes nothing until Apply, then reports the checks", async ({
  page,
}) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const name = nameOf(original, stop.place_id);
  const operations = [{ op: "move", place_id: stop.place_id, day: 2 }];
  const state = await mockEditing(page, () => ({ status: 200, body: afterMove(original) }));

  const panel = await openChat(
    page,
    proposalAnswer(operations, [`Move ${name} to day 2`]),
    "Move the first stop to day 2",
  );
  const card = panel.getByLabel("Proposed change");
  await expect(card).toContainText(`Move ${name} to day 2`);
  await expect(card).toContainText("Checks after the change: 20 of 20 pass.");
  expect(state.patches).toEqual([]); // asking changed nothing
  await expect(dayTab(page, 1)).toContainText("5 stops");

  await card.getByRole("button", { name: "Apply this change" }).click();
  await expect(panel.getByText(/^Done: Move .* to day 2\./)).toBeVisible();
  await expect(panel.getByText(/checks pass/)).toBeVisible();
  expect(state.patches).toEqual([{ operations }]); // the same operations, through the same PATCH
  await expect(card).toContainText("Applied.");
  await expect(dayTab(page, 2)).toContainText("6 stops");
});

test("declining a proposal leaves the plan alone", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const state = await mockEditing(page, () => ({ status: 200, body: afterMove(original) }));
  const panel = await openChat(
    page,
    proposalAnswer([{ op: "remove", place_id: stop.place_id }], ["Remove a stop from the plan"]),
    "drop it",
  );
  await panel.getByRole("button", { name: "No thanks" }).click();
  await expect(panel.getByText("Okay, I left your plan as it was.")).toBeVisible();
  await expect(panel.getByLabel("Proposed change")).toContainText("Not applied.");
  expect(state.patches).toEqual([]);
  await expect(dayTab(page, 1)).toContainText("5 stops");
});

test("a proposal that no longer fits when applied is explained, with a fix to try", async ({
  page,
}) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const victim = original.result.days[1].stops[0];
  const operations = [{ op: "move", place_id: stop.place_id, day: 2 }];
  const fix = { op: "remove", place_id: victim.place_id };
  const state = await mockEditing(page, (body) =>
    body.operations.length === 1
      ? {
          status: 409,
          body: {
            rejected: true,
            detail: "no room",
            problems: [{ place_id: victim.place_id, name: "X", day: 2, message: "There is no room on Tue 15 Dec." }],
            violations: [],
            suggestions: [{ message: "Remove X and everything else fits.", operation: fix }],
          },
        }
      : { status: 200, body: afterMove(original) },
  );
  const panel = await openChat(page, proposalAnswer(operations, ["Move a stop to day 2"]), "move it");
  await panel.getByRole("button", { name: "Apply this change" }).click();
  await expect(panel.getByText(/That no longer fits, so nothing was changed\. There is no room/)).toBeVisible();
  await expect(panel.getByLabel("Proposed change")).toContainText("Could not be applied.");

  await panel.getByRole("button", { name: "Apply this fix and my change" }).click();
  await expect(panel.getByText(/^Done: Remove X and everything else fits\./)).toBeVisible();
  expect(state.patches.at(-1).operations).toEqual([fix, ...operations]);
});

// ---- weather-aware swaps ----------------------------------------------------------------------

/** A trip whose latest rain check holds a swap proposal, as GET/POST weather/check returns it. */
function withProposal(t, operations) {
  const wet = FIRST(t);
  return {
    ...t,
    weather: {
      checked_at: "2026-12-01T08:00:00Z",
      status: "proposal",
      message: "Rain is likely during 1 outdoor stop.",
      threshold: 60,
      wet: [
        { place_id: wet.place_id, name: nameOf(t, wet.place_id), date: "2026-12-14", day: 1, start: "09:05", rain_pct: 80 },
      ],
      tags: { [wet.place_id]: { tag: "outdoor", source: "inferred" } },
      dismissed: null,
      proposal: {
        rev: 0,
        signature: "abc",
        operations,
        lines: ["Move the park to day 2", "Move a museum to day 1"],
        wet: [],
        still_wet: 0,
        checks_passed: 20,
        checks_total: 20,
      },
    },
  };
}

test("a rain proposal shows in a banner and Accept applies it through the normal edit", async ({
  page,
}) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  const operations = [
    { op: "move", place_id: stop.place_id, day: 2 },
    { op: "move", place_id: original.result.days[1].stops[0].place_id, day: 1 },
  ];
  const state = await mockEditing(page, () => ({ status: 200, body: afterMove(original) }));
  state.current = withProposal(original, operations);
  const checks = [];
  await page.route(`**/api/trips/${TRIP_ID}/weather/check*`, (route) => {
    checks.push(new URL(route.request().url()).searchParams.get("force"));
    return route.fulfill(json(state.current));
  });

  await page.goto(`/trips/${TRIP_ID}`);
  const banner = page.getByRole("region", { name: "Weather swap" });
  await expect(banner).toContainText("Rain is likely during 1 outdoor stop.");
  await expect(banner).toContainText("80% chance of rain");
  await expect(banner).toContainText("we guessed this is an outdoor place"); // inferred tags are labelled
  await expect(banner).toContainText("Checks after the swap: 20 of 20 pass.");
  expect(state.patches).toEqual([]); // showing it changed nothing
  expect(checks).toEqual(["false"]); // opening the trip ran one check

  await banner.getByRole("button", { name: "Accept swap" }).click();
  await expect(page.getByText("Plan updated.")).toBeVisible();
  expect(state.patches).toEqual([{ operations }]); // the proposal's operations, through PATCH /items
  await expect(banner).toHaveCount(0); // re-checked: no longer a problem
  expect(checks).toEqual(["false", "true"]);
  await expect(dayTab(page, 2)).toContainText("6 stops");
});

test("rejecting a rain proposal leaves the plan alone and remembers the answer", async ({ page }) => {
  const original = ORIGINAL();
  const operations = [{ op: "move", place_id: FIRST(original).place_id, day: 2 }];
  const state = await mockEditing(page, () => ({ status: 200, body: afterMove(original) }));
  state.current = withProposal(original, operations);
  await page.route(`**/api/trips/${TRIP_ID}/weather/check*`, (route) => route.fulfill(json(state.current)));
  let dismissed = 0;
  await page.route(`**/api/trips/${TRIP_ID}/weather/dismiss`, (route) => {
    dismissed += 1;
    state.current = { ...original, weather: { ...state.current.weather, status: "dismissed", proposal: null } };
    return route.fulfill(json(state.current));
  });

  await page.goto(`/trips/${TRIP_ID}`);
  const banner = page.getByRole("region", { name: "Weather swap" });
  await banner.getByRole("button", { name: "No thanks" }).click();
  await expect(banner).toHaveCount(0);
  expect(dismissed).toBe(1);
  expect(state.patches).toEqual([]);
  await expect(dayTab(page, 1)).toContainText("5 stops");
});

test("when no swap fits, the banner says rain is likely and offers nothing to apply", async ({ page }) => {
  const original = ORIGINAL();
  const stop = FIRST(original);
  await mockEditing(page, () => ({ status: 200, body: original }));
  const base = withProposal(original, []).weather;
  const state = { ...original, weather: { ...base, status: "no_fix", proposal: null, message: "Rain is likely during 1 outdoor stop, and no swap that keeps the plan valid was found." } };
  await page.route(`**/api/trips/${TRIP_ID}`, (route) =>
    route.request().method() === "GET" ? route.fulfill(json(state)) : route.fallback(),
  );
  await page.route(`**/api/trips/${TRIP_ID}/weather/check*`, (route) => route.fulfill(json(state)));

  await page.goto(`/trips/${TRIP_ID}`);
  const banner = page.getByRole("region", { name: "Weather" });
  await expect(banner).toContainText("no swap that keeps the plan valid");
  await expect(banner).toContainText(nameOf(original, stop.place_id));
  await expect(banner.getByRole("button")).toHaveCount(0);
});
