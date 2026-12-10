import { expect, test } from "@playwright/test";
import fs from "node:fs";

const OUT = "acceptance-out";
fs.mkdirSync(OUT, { recursive: true });
const shot = (page, name, opts = {}) =>
  page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true, ...opts });
const note = (name, data) =>
  fs.writeFileSync(`${OUT}/${name}.json`, JSON.stringify(data, null, 2));

const iso = (n) => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
const START = iso(30);
const MID = iso(31);
const END = iso(32);
const dayTab = (page, n) => page.getByRole("tab", { name: new RegExp(`^Day ${n}\\b`) });

let errors = [];
test.beforeEach(({ page }) => {
  errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
});

test.describe.configure({ mode: "default" }); // one failed item must not hide the rest

// State outlives a failed test (Playwright starts a fresh worker after a failure), so a later item
// can still use the trip an earlier one created.
const STATE_FILE = `${OUT}/state.json`;
const state = new Proxy(
  { stuckA: false, stuckB: false, ...(fs.existsSync(STATE_FILE) && process.env.E2E_KEEP_STATE ? JSON.parse(fs.readFileSync(STATE_FILE, "utf8")) : {}) },
  {
    set(target, key, value) {
      target[key] = value;
      fs.writeFileSync(STATE_FILE, JSON.stringify(target));
      return true;
    },
  },
);

// The page talks to the API from its own origin, with its own cookies: do the same here, so what
// is checked is what a traveller gets (including whether the browser sends the session cookie
// across sites). E2E_API_URL is the API address when the site does not proxy /api itself.
const API = process.env.E2E_API_URL || "";
function pr(page) {
  const call = async (method, path, opts = {}) => {
    const r = await page.evaluate(
      async ({ method, url, data, headers }) => {
        const res = await fetch(url, {
          method,
          credentials: "include",
          headers: { "Content-Type": "application/json", "X-Waypoint": "1", ...headers },
          body: data === undefined ? undefined : JSON.stringify(data),
        });
        const bytes = new Uint8Array(await res.arrayBuffer());
        let bin = "";
        bytes.forEach((b) => (bin += String.fromCharCode(b)));
        return { status: res.status, headers: Object.fromEntries(res.headers), b64: btoa(bin) };
      },
      { method, url: API + path, data: opts.data, headers: opts.headers ?? {} },
    );
    const body = Buffer.from(r.b64, "base64");
    return {
      status: () => r.status,
      ok: () => r.status < 400,
      headers: () => r.headers,
      body: async () => body,
      text: async () => body.toString(),
      json: async () => JSON.parse(body.toString()),
    };
  };
  return {
    get: (p, o) => call("GET", p, o),
    post: (p, o) => call("POST", p, o),
    patch: (p, o) => call("PATCH", p, o),
  };
}

async function waitForBackend(page) {
  await page.goto("/");
  await expect(page.getByText("planner is waking up")).toHaveCount(0, { timeout: 150000 });
}

// ---- 1 -------------------------------------------------------------------------------------
test("1. new single-city trip: form -> live progress -> itinerary", async ({ page }) => {
  await waitForBackend(page);
  await page.getByRole("combobox", { name: "Destination" }).fill("Jaipur");
  await page.getByRole("option", { name: /Jaipur, RJ, India/ }).click();
  await page.getByLabel("Start date").fill(START);
  await page.getByLabel("End date").fill(END);
  await shot(page, "1a-form");
  await page.getByRole("button", { name: "Plan my trip" }).click();

  await expect(page).toHaveURL(/\/trips\/[0-9a-f]+\/generating/);
  state.tripId = page.url().match(/trips\/([0-9a-f]+)/)[1];
  await expect(page.getByRole("list", { name: "Planning steps" })).toBeVisible();
  await page.waitForTimeout(8000);
  await shot(page, "1b-progress");
  const progressText = await page.getByRole("list", { name: "Planning steps" }).innerText();

  await expect(page).toHaveURL(new RegExp(`/trips/${state.tripId}$`), { timeout: 120000 }).catch(async () => {
    state.stuckA = true; // the server finished (see the API), the page did not move on by itself
    await shot(page, "tripId-STUCK-on-generating");
    await page.goto(`/trips/${state.tripId}`);
  });
  expect.soft(state.stuckA, "the progress page opens the itinerary by itself").toBe(false);
  await expect(page.getByText("Constraints checked")).toBeVisible();
  await page.waitForTimeout(3000); // let tiles and photos load
  await shot(page, "1c-itinerary");

  const markers = await page.locator(".leaflet-marker-icon").count();
  const routePaths = await page.locator(".leaflet-overlay-pane path").count();
  const credits = await page.locator("figcaption", { hasText: "Photo:" }).count();
  const trip = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  const links = await page.getByRole("link", { name: /Booking\.com|Airbnb|Google Maps/ }).count();
  note("1-evidence", {
    tripId: state.tripId,
    progressText,
    markers,
    routePaths,
    photoCredits: credits,
    stayLinks: links,
    stay: trip.result.stay?.hotel?.name,
    climate: trip.result.climate && { month: trip.result.climate.month, max: trip.result.climate.avg_max_c },
    routesInPlan: trip.result.days.filter((d) => d.route).length,
    checks: trip.result.checks,
    status: trip.status,
    usageCalls: trip.usage_calls?.length,
  });
  expect(markers, "map markers").toBeGreaterThan(0);
  expect(routePaths, "road route lines on the map").toBeGreaterThan(0);
  expect(credits, "photos with credits").toBeGreaterThan(0);
  await expect(page.getByText("Where to stay")).toBeVisible();
  expect(links, "booking links").toBeGreaterThan(0);
  await expect(page.getByText(/^Weather in /)).toBeVisible();
  expect(trip.result.checks.failed).toBe(0);
  expect(errors).toEqual([]);
});

// ---- 2 -------------------------------------------------------------------------------------
test("2. multi-city trip with a travel day", async ({ browser }) => {
  // a fresh browser: the first one has used one of its two daily generations
  const context = await browser.newContext();
  const page = await context.newPage();
  await waitForBackend(page);
  await page.getByLabel("Visit more than one city").check();
  const pick = async (i, text, option) => {
    await page.getByRole("combobox", { name: `City ${i}` }).fill(text);
    await page.getByRole("option", { name: option }).click();
  };
  await pick(1, "Jaipur", /Jaipur, RJ, India/);
  await pick(2, "Agra", /Agra, UP, India/);
  await page.getByLabel("Start date").fill(START);
  const rows = page.locator("ol[aria-label='Cities in travel order'] > li");
  await rows.nth(0).getByLabel("Nights").fill("2");
  await rows.nth(1).getByLabel("Nights").fill("2");
  await shot(page, "2a-form");
  await page.getByRole("button", { name: "Plan my trip" }).click();
  await expect(page).toHaveURL(/\/trips\/[0-9a-f]+\/generating/);
  state.multiId = page.url().match(/trips\/([0-9a-f]+)/)[1];
  await expect(page.getByRole("heading", { name: "Travel between cities" })).toBeVisible();
  await page.waitForTimeout(8000);
  await shot(page, "2b-progress");
  await expect(page).toHaveURL(new RegExp(`/trips/${state.multiId}$`), { timeout: 120000 }).catch(async () => {
    state.stuckB = true; // the server finished (see the API), the page did not move on by itself
    await shot(page, "multiId-STUCK-on-generating");
    await page.goto(`/trips/${state.multiId}`);
  });
  expect.soft(state.stuckB, "the progress page opens the itinerary by itself").toBe(false);
  await expect(page.getByRole("tablist", { name: "Cities" })).toBeVisible();
  // the travel day is a day with no sightseeing stops: open it
  const travelDay = page.getByRole("tab", { name: /Day \d.* 0 stops/ }).first();
  await travelDay.click();
  await expect(page.getByLabel(/^Travel from /)).toBeVisible();
  await page.waitForTimeout(2000);
  await shot(page, "2c-itinerary");
  const trip = await (await pr(page).get(`/api/trips/${state.multiId}`)).json();
  note("2-evidence", {
    tripId: state.multiId,
    status: trip.status,
    transfers: trip.result.transfers.map((t) => ({
      date: t.date, from: t.from_city, to: t.to_city, mode: t.chosen_mode, depart: t.depart, arrive: t.arrive,
      options: t.options.map((o) => `${o.mode} ${o.minutes}min${o.estimated ? " (estimate)" : ""}`),
    })),
    checks: trip.result.checks,
    legs: trip.result.legs.map((l) => ({ city: l.city, days: l.days.length, stops: l.days.map((d) => d.stops.length) })),
  });
  expect(trip.result.transfers.length).toBe(1);
  expect(trip.result.checks.failed).toBe(0);
  await context.close();
});

// ---- 3 -------------------------------------------------------------------------------------
test("3. drag a stop to another day; an impossible move is refused with a reason", async ({ page }) => {
  await page.goto(`/trips/${state.tripId}`);
  await expect(page.getByText("Constraints checked")).toBeVisible();
  const before = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  const stop = before.result.days[0].stops[0].place_id;
  const name = before.result.places.find((p) => p.id === stop).name;
  const counts0 = before.result.days.map((d) => d.stops.length);

  const handle = page.getByRole("button", { name: new RegExp(`^Drag ${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) });
  await handle.scrollIntoViewIfNeeded();
  const target = await dayTab(page, 2).boundingBox();
  const from = await handle.boundingBox();
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(from.x + from.width / 2 + 10, from.y + from.height / 2 + 10, { steps: 3 });
  await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 12 });
  await page.mouse.up();
  await expect(page.getByText(/Plan updated\.|That change does not fit/)).toBeVisible({ timeout: 90000 });
  await shot(page, "3a-after-drag");
  const after = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  const moved = after.result.days[1].stops.some((s) => s.place_id === stop);
  note("3a-evidence", { stop: name, before: counts0, after: after.result.days.map((d) => d.stops.length), moved, versions: after.version_count, checksFailed: after.result.checks.failed });
  expect(moved || after.version_count === 0, "the stop moved, or the plan said why not").toBeTruthy();

  // an impossible move: pin a stop at a time its place is closed (night), or after the day ends
  await page.reload();
  await expect(page.getByText("Constraints checked")).toBeVisible();
  let refusal = null;
  const trial = [];
  for (const time of ["03:00", "23:30"]) {
    for (let i = 0; i < 3 && !refusal; i++) {
      const res = await pr(page).patch(`/api/trips/${state.tripId}/items`, {
        headers: { "X-Waypoint": "1" },
        data: { operations: [{ op: "pin", place_id: after.result.days[0].stops[i]?.place_id ?? stop, time }] },
      });
      trial.push({ i, time, status: res.status() });
      if (res.status() === 409) refusal = await res.json();
      else if (res.status() === 200) await pr(page).post(`/api/trips/${state.tripId}/undo`, { headers: { "X-Waypoint": "1" } });
    }
  }
  note("3b-evidence", { trial, refusal });
  expect(refusal, "an impossible pin is refused (409) with a reason").not.toBeNull();
  // and the same refusal as the page shows it
  const names = after.result.places;
  const refusedStop = refusal.problems?.[0]?.place_id;
  const refusedName = names.find((p) => p.id === refusedStop)?.name;
  await page.reload();
  const open = page.getByRole("button", { name: `Edit ${refusedName ?? name}` });
  await open.click();
  await page.getByLabel(`Pin ${refusedName ?? name} to a start time`).fill(trial.at(-1).time);
  await page.getByRole("button", { name: "Pin time" }).click();
  await expect(page.getByText("That change does not fit, so your plan was not changed.")).toBeVisible({ timeout: 90000 });
  await shot(page, "3b-refused");
  expect(refusal.problems.length + refusal.violations.length).toBeGreaterThan(0);
});

// ---- 4 -------------------------------------------------------------------------------------
test("4. chatbot: guide link for a city question; plan edited only after confirmation", async ({ page }) => {
  await page.goto(`/trips/${state.tripId}`);
  await expect(page.getByText("Constraints checked")).toBeVisible();
  await page.getByRole("button", { name: "Ask about this trip" }).click();
  const box = page.getByLabel("Your question");
  await box.fill("How do I get around Jaipur? Are taxis a good option?");
  await page.getByRole("button", { name: "Send" }).click();
  const dialog = page.getByRole("dialog", { name: "Ask about this trip" });
  await expect(dialog.getByRole("link", { name: /Wikivoyage|guide/i }).first()).toBeVisible({ timeout: 180000 });
  await shot(page, "4a-answer");
  const answer = await dialog.innerText();

  const t0 = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  const stop = t0.result.days[0].stops[0].place_id;
  const name = t0.result.places.find((p) => p.id === stop).name;
  await box.fill(`Please move ${name} to day 3.`);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Proposed change")).toBeVisible({ timeout: 180000 });
  await shot(page, "4b-proposal");
  const t1 = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  expect(t1.version_count, "nothing is applied before confirmation").toBe(t0.version_count);
  expect(t1.result.days).toEqual(t0.result.days);
  await page.getByRole("button", { name: "Apply this change" }).click();
  await expect(page.getByText(/Plan updated|applied|Applied/i).first()).toBeVisible({ timeout: 90000 });
  const t2 = await (await pr(page).get(`/api/trips/${state.tripId}`)).json();
  await shot(page, "4c-applied");
  note("4-evidence", {
    answerHasGuideLink: /wikivoyage/i.test(answer),
    versionBefore: t0.version_count, versionAfterProposal: t1.version_count, versionAfterApply: t2.version_count,
    movedTo: t2.result.days.findIndex((d) => d.stops.some((s) => s.place_id === stop)) + 1,
    checksFailed: t2.result.checks.failed,
  });
  expect(t2.version_count).toBe(t0.version_count + 1);
});

// ---- 6 -------------------------------------------------------------------------------------
test("6. group trip: two members, merged plan, a vote that changes the plan, fairness panel", async ({ browser }) => {
  const organiser = await browser.newContext();
  const memberCtx = await browser.newContext();
  const o = await organiser.newPage();
  const m = await memberCtx.newPage();
  await m.goto("/");
  await waitForBackend(o);
  const api = pr(o);
  const H = { "X-Waypoint": "1" };
  const created = await (await api.post("/api/groups", { headers: H, data: { name: "Asha", destination: "Jaipur", start_date: START, end_date: MID, pace: "balanced" } })).json();
  state.group = created;
  const joined = await (await pr(m).post("/api/groups/join", { headers: H, data: { token: created.invite_token, name: "Ben" } })).json();
  const profile = (data, id, token, ctx) => ctx.post(`/api/groups/${id}/profile?token=${encodeURIComponent(token)}`, { headers: H, data });
  expect((await profile({ budget_max: 300, interests: { history: 5, food: 1 }, must_dos: [], dealbreakers: [] }, created.id, created.organiser_token, api)).ok()).toBeTruthy();
  expect((await profile({ budget_max: 150, interests: { nature: 5, markets: 4, food: 3 }, must_dos: [], dealbreakers: [] }, created.id, joined.member_token, pr(m))).ok()).toBeTruthy();

  await o.goto(`/groups/${created.id}?token=${encodeURIComponent(created.organiser_token)}`);
  await expect(o.getByRole("list", { name: "Members" })).toContainText("Ben");
  await shot(o, "6a-group-before-plan");
  const plan = await api.post(`/api/groups/${created.id}/plan?token=${encodeURIComponent(created.organiser_token)}`, { headers: H });
  expect(plan.status(), await plan.text()).toBe(202);
  const { trip_id: tripId } = await plan.json();
  state.groupTrip = tripId;
  let view;
  await expect.poll(async () => {
    view = await (await api.get(`/api/groups/${created.id}?token=${encodeURIComponent(created.organiser_token)}`)).json();
    return view.status;
  }, { timeout: 600000, intervals: [5000] }).toMatch(/planned|done|ready|complete|voting/i);
  const trip0 = await (await api.get(`/api/trips/${tripId}`)).json();
  await o.reload();
  await expect(o.getByText("Is the plan fair?")).toBeVisible({ timeout: 60000 });
  await shot(o, "6b-group-plan-fairness");

  const ballots = view.ballots ?? [];
  const evidence = { groupStatus: view.status, merged: view.merged, ballots: ballots.length, fairness: view.fairness, tripStatus: trip0.status, checks: trip0.result?.checks };
  if (ballots.length) {
    const ballot = ballots[0];
    const alt = ballot.options.find((x) => !x.current) ?? ballot.options[1];
    evidence.ballot = { id: ballot.id, day: ballot.day, options: ballot.options.map((x) => x.name), chosen: alt.name };
    await api.post(`/api/groups/${created.id}/ballots/${ballot.id}/vote?token=${encodeURIComponent(created.organiser_token)}`, { headers: H, data: { place_id: alt.place_id } });
    await pr(m).post(`/api/groups/${created.id}/ballots/${ballot.id}/vote?token=${encodeURIComponent(joined.member_token)}`, { headers: H, data: { place_id: alt.place_id } });
    await expect.poll(async () => {
      const v = await (await api.get(`/api/groups/${created.id}?token=${encodeURIComponent(created.organiser_token)}`)).json();
      return v.ballots.find((b) => b.id === ballot.id)?.status;
    }, { timeout: 120000, intervals: [3000] }).toMatch(/applied|failed|closed/);
    const after = await (await api.get(`/api/trips/${tripId}`)).json();
    const stopsOf = (t) => t.result.days.flatMap((d) => d.stops.map((s) => s.place_id));
    evidence.planChanged = JSON.stringify(stopsOf(after)) !== JSON.stringify(stopsOf(trip0));
    evidence.chosenInPlan = stopsOf(after).includes(alt.place_id);
    evidence.ballotStatus = (await (await api.get(`/api/groups/${created.id}?token=${encodeURIComponent(created.organiser_token)}`)).json()).ballots.find((b) => b.id === ballot.id)?.status;
    evidence.checksAfter = after.result.checks;
    await o.reload();
    await shot(o, "6c-after-vote");
  }
  note("6-evidence", evidence);
  expect(ballots.length, "the plan has at least one contested slot to vote on").toBeGreaterThan(0);
  expect(evidence.planChanged && evidence.chosenInPlan, "the vote changed the plan").toBeTruthy();
  await m.close();
});

// ---- 7 (sharing) -------------------------------------------------
test("7. revoking a share link", async ({ page, browser }) => {
  await page.goto("/");
  // share and revoke on trip A, as its (anonymous) owner
  await page.goto(`/trips/${state.tripId}`);
  await page.getByRole("button", { name: "Share" }).click();
  const link = await page.getByLabel("Share link").inputValue();
  await shot(page, "7b-share");
  const reader = await browser.newContext();
  const rp = await reader.newPage();
  await rp.goto(link);
  await expect(rp.getByText("Constraints checked")).toBeVisible({ timeout: 120000 });
  await expect(rp.getByRole("button", { name: /^Edit / })).toHaveCount(0);
  await page.getByRole("button", { name: "Stop sharing" }).click();
  await expect(page.getByLabel("Share link")).toHaveCount(0);
  await rp.reload();
  await expect(rp.getByText(/turned off|could not find/i).first()).toBeVisible({ timeout: 120000 });
  await shot(rp, "7c-revoked");
  note("7b-evidence", { link, readOnlyWorked: true, revoked: true });
  await reader.close();
});

// ---- 8 -------------------------------------------------------------------------------------
test("8. PDF export", async ({ page }) => {
  await page.goto(`/trips/${state.tripId}`);
  const href = await page.getByRole("link", { name: "Download PDF" }).getAttribute("href");
  const res = await pr(page).get(`/api/trips/${state.tripId}/pdf`, { timeout: 180000 });
  const body = await res.body();
  fs.writeFileSync(`${OUT}/trip-A.pdf`, body);
  const multi = await pr(page).get(`/api/trips/${state.multiId}/pdf`, { timeout: 180000 });
  fs.writeFileSync(`${OUT}/trip-B.pdf`, await multi.body());
  const again = await pr(page).get(`/api/trips/${state.tripId}/pdf`);
  note("8-evidence", { href, status: res.status(), type: res.headers()["content-type"], bytes: body.length, cache: res.headers()["x-pdf-cache"], second: again.headers()["x-pdf-cache"], multiStatus: multi.status() });
  expect(res.status()).toBe(200);
  expect(body.subarray(0, 4).toString()).toBe("%PDF");
});
