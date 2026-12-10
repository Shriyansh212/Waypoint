// Group trips against a mocked backend: create, invite, join, submit preferences, see the
// fairness panel, vote, close the vote, and get live updates over Server-Sent Events. The merging,
// filtering and scheduling are covered by the backend tests; these check what the pages send and
// how they present what comes back.
import { expect, test } from "@playwright/test";
import { failOnPageErrors, mockBackend } from "../support.js";

let errors;
test.beforeEach(({ page }) => {
  errors = [];
  failOnPageErrors(page, errors);
});
test.afterEach(() => {
  expect(errors, "uncaught page errors").toEqual([]);
});

const GID = "g1abc";
const ORGANISER = "org.token";
const MEMBER = "mem.token";
const INVITE = "inv.token";

const json = (body, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});

const MEMBERS = [
  { id: "m1", name: "Asha", role: "organiser", submitted: true },
  { id: "m2", name: "Ben", role: "member", submitted: true },
];

const BALLOT = {
  id: "b1",
  day: 2,
  position: 3,
  start: "14:00",
  duration_min: 60,
  status: "open",
  winner: null,
  note: null,
  votes: {},
  voted: [],
  options: [
    { place_id: "geoapify:7", name: "Laxmi Misthan Bhandar", serves: ["m2"], current: true },
    { place_id: "geoapify:11", name: "Johari Bazaar", serves: ["m1"], current: false },
    { place_id: "geoapify:12", name: "Planetarium", serves: ["m1", "m2"], current: false },
  ],
};

const FAIRNESS = [
  {
    member_id: "m1",
    name: "Asha",
    interest_pct: 80,
    must_do_pct: 100,
    stops_serving: 5,
    interests: [
      { interest: "history", weight: 4, stops: 4 },
      { interest: "nightlife", weight: 1, stops: 0 },
    ],
    must_dos: [{ name: "Amber Fort", covered: true, place: "Amber Fort" }],
  },
  {
    member_id: "m2",
    name: "Ben",
    interest_pct: 25,
    must_do_pct: 50,
    stops_serving: 2,
    interests: [{ interest: "food", weight: 5, stops: 0 }],
    must_dos: [
      { name: "Chokhi Dhani", covered: true, place: "Chokhi Dhani" },
      { name: "Hawa Mahal", covered: false, place: null },
    ],
  },
];

function view(you, overrides = {}) {
  const me = MEMBERS.find((m) => m.id === you);
  return {
    id: GID,
    status: "collecting",
    destination: "Jaipur",
    start_date: "2026-12-07",
    end_date: "2026-12-08",
    pace: "balanced",
    you: { ...me, you: true },
    your_profile: null,
    members: MEMBERS.map((m) => ({ ...m, you: m.id === you })),
    merged: null,
    trip_id: null,
    fairness: [],
    ballots: [],
    invite_token: you === "m1" ? INVITE : null,
    last_event: 3,
    error: null,
    ...overrides,
  };
}

/** The group endpoints, from a small in-memory state. `state.view` is what GET returns. */
async function mockGroup(page, state) {
  await mockBackend(page);
  state.calls = [];
  state.bodies = {};
  await page.route(/\/api\/groups/, async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    state.calls.push(`${method} ${path}`);
    if (path === "/api/groups" && method === "POST") {
      state.bodies.create = req.postDataJSON();
      return route.fulfill(
        json(
          { id: GID, member_id: "m1", organiser_token: ORGANISER, invite_token: INVITE },
          201,
        ),
      );
    }
    if (path === "/api/groups/join") {
      state.bodies.join = req.postDataJSON();
      return route.fulfill(json({ group_id: GID, member_id: "m2", member_token: MEMBER }));
    }
    if (path === `/api/groups/${GID}/events`) {
      // one event, and a long reconnect delay so the stream does not loop during the test
      const body = state.events ?? "retry: 600000\n\n";
      return route.fulfill({
        status: 200,
        headers: { "cache-control": "no-cache" },
        contentType: "text/event-stream",
        body,
      });
    }
    if (path === `/api/groups/${GID}` && method === "GET") {
      state.gets = (state.gets ?? 0) + 1;
      state.tokens = [...(state.tokens ?? []), url.searchParams.get("token")];
      return route.fulfill(json(state.next && state.gets > 1 ? state.next : state.view));
    }
    if (path === `/api/groups/${GID}/profile`) {
      state.bodies.profile = req.postDataJSON();
      state.view = view("m2", {
        your_profile: req.postDataJSON(),
        members: state.view.members,
      });
      return route.fulfill(json(state.view));
    }
    if (path === `/api/groups/${GID}/plan`) {
      state.bodies.plan = true;
      return route.fulfill(json({ trip_id: "trip1" }, 202));
    }
    if (path.endsWith("/vote")) {
      state.bodies.vote = req.postDataJSON();
      const ballot = {
        ...state.view.ballots[0],
        votes: { [state.view.you.id]: state.bodies.vote.place_id },
        voted: [state.view.you.id],
      };
      state.view = { ...state.view, ballots: [ballot] };
      return route.fulfill(json(state.view));
    }
    if (path.endsWith("/votes/close")) {
      state.bodies.close = true;
      const ballot = { ...state.view.ballots[0], status: "applied", winner: "geoapify:11" };
      state.view = { ...state.view, ballots: [ballot] };
      return route.fulfill(json(state.view));
    }
    return route.fulfill(json({ detail: `unmocked ${method} ${path}` }, 599));
  });
}

test("the organiser creates a group and gets an invite link to share", async ({ page }) => {
  const state = { view: view("m1") };
  await mockGroup(page, state);
  await page.goto("/groups/new");
  await page.getByLabel("Your name").fill("Asha");
  await page.getByLabel("Destination").fill("Jaipur");
  await page.getByRole("button", { name: "Create the group" }).click();

  await expect(page).toHaveURL(new RegExp(`/groups/${GID}\\?t=${ORGANISER}`));
  expect(state.bodies.create).toMatchObject({ name: "Asha", destination: "Jaipur", pace: "balanced" });
  await expect(page.getByRole("heading", { name: "Group trip to Jaipur" })).toBeVisible();
  const invite = await page.getByLabel("Invite link").inputValue();
  expect(invite).toMatch(new RegExp(`/join/${INVITE}$`));
  // every read carries the token from the link
  expect(state.tokens.every((t) => t === ORGANISER)).toBe(true);
});

test("a member joins from the invite link and submits their preferences", async ({ page }) => {
  const state = {
    view: view("m2", { members: MEMBERS.map((m) => ({ ...m, submitted: false, you: m.id === "m2" })) }),
  };
  await mockGroup(page, state);
  await page.goto(`/join/${INVITE}`);
  await page.getByLabel("Your name").fill("Ben");
  await page.getByRole("button", { name: "Join" }).click();

  await expect(page).toHaveURL(new RegExp(`/groups/${GID}\\?t=${MEMBER}`));
  expect(state.bodies.join).toEqual({ token: INVITE, name: "Ben" });
  await expect(page.getByText("Group trip to Jaipur")).toBeVisible();
  await expect(page.getByLabel("Invite link")).toHaveCount(0); // only the organiser shares it

  await page.getByLabel("Highest").fill("7040"); // rupees: 80 dollars
  await page.getByLabel("Lowest").fill("1760"); // rupees: 20 dollars
  await page.getByLabel("Food weight").selectOption("5");
  await page.getByLabel("History weight").selectOption("1");
  await page.getByLabel("Must-dos").fill("Chokhi Dhani\nHawa Mahal");
  await page.getByLabel("Dealbreakers").fill("nightlife, zoo");
  await page.getByRole("button", { name: "Save my preferences" }).click();

  await expect(page.getByRole("button", { name: "Update my preferences" })).toBeVisible();
  expect(state.bodies.profile).toEqual({
    budget_min: 20,
    budget_max: 80,
    interests: { food: 5, history: 1 }, // weights of zero are left out
    must_dos: ["Chokhi Dhani", "Hawa Mahal"],
    dealbreakers: ["nightlife", "zoo"],
  });
});

test("a budget range that makes no sense is stopped before it is sent", async ({ page }) => {
  const state = { view: view("m2") };
  await mockGroup(page, state);
  await page.goto(`/groups/${GID}?t=${MEMBER}`);
  await page.getByLabel("Lowest").fill("200");
  await page.getByLabel("Highest").fill("100");
  await page.getByRole("button", { name: "Save my preferences" }).click();
  await expect(page.getByRole("alert")).toContainText("lowest budget is above");
  expect(state.bodies.profile).toBeUndefined();
});

test("a joiner appears live, without a reload, when the server announces it", async ({ page }) => {
  const before = view("m1", { members: MEMBERS.slice(0, 1).map((m) => ({ ...m, you: true })) });
  const after = view("m1");
  const state = {
    view: before,
    next: after, // what the page reads after the first time
    events:
      "retry: 600000\n\nid: 4\nevent: joined\n" +
      `data: ${JSON.stringify({ seq: 4, kind: "joined", message: "Ben joined", member_id: "m2" })}\n\n`,
  };
  await mockGroup(page, state);
  await page.goto(`/groups/${GID}?t=${ORGANISER}`);

  await expect(page.getByRole("list", { name: "Members" }).getByText("Ben")).toBeVisible();
  await expect(page.getByLabel("Recent activity").getByText("Ben joined")).toBeVisible();
  expect(state.gets).toBeGreaterThanOrEqual(2); // it re-read the group because of the event
});

test("the organiser plans the trip for the people who have submitted", async ({ page }) => {
  const state = { view: view("m1") };
  await mockGroup(page, state);
  await page.goto(`/groups/${GID}?t=${ORGANISER}`);
  await page.getByRole("button", { name: "Plan the trip for 2 people" }).click();
  await expect.poll(() => state.bodies.plan).toBe(true);
});

const planned = (you, ballot = BALLOT) =>
  view(you, {
    status: "planned",
    trip_id: "trip1",
    fairness: FAIRNESS,
    ballots: [ballot],
    your_profile: { interests: { food: 5 }, must_dos: [], dealbreakers: [] },
  });

test("the fairness panel shows each member how much of what they asked for is covered", async ({
  page,
}) => {
  await mockGroup(page, { view: planned("m2") });
  await page.goto(`/groups/${GID}?t=${MEMBER}`);

  const panel = page.getByLabel("Fairness by member");
  await expect(panel.getByRole("listitem")).toHaveCount(2);
  const asha = panel.getByRole("listitem").filter({ hasText: "Asha" });
  await expect(asha.getByRole("progressbar", { name: "Interests covered" })).toHaveAttribute(
    "aria-valuenow",
    "80",
  );
  await expect(asha.getByRole("progressbar", { name: "Must-dos covered" })).toHaveAttribute(
    "aria-valuenow",
    "100",
  );
  const ben = panel.getByRole("listitem").filter({ hasText: "Ben" });
  await expect(ben).toContainText("Missing: Hawa Mahal");
  await expect(ben).toContainText("No stop yet for: food");
  await expect(page.getByRole("link", { name: "Open the itinerary" })).toHaveAttribute(
    "href",
    "/trips/trip1",
  );
});

test("members vote between the options for a contested stop", async ({ page }) => {
  const state = { view: planned("m2") };
  await mockGroup(page, state);
  await page.goto(`/groups/${GID}?t=${MEMBER}`);

  const ballots = page.getByLabel("Ballots");
  await expect(ballots).toContainText("Day 2, stop 3 · around 14:00");
  await expect(ballots.getByRole("radio")).toHaveCount(3);
  await expect(ballots.getByText("in the plan now")).toBeVisible();
  await expect(ballots).toContainText("Suits Asha, Ben");
  await expect(ballots).toContainText("0 of 2 have voted");

  await ballots.getByRole("radio", { name: /Johari Bazaar/ }).check();
  expect(state.bodies.vote).toEqual({ place_id: "geoapify:11" });
  await expect(ballots.getByRole("radio", { name: /Johari Bazaar/ })).toBeChecked();
  await expect(ballots).toContainText("1 of 2 have voted · you can change your vote");
  // only the organiser can close the vote
  await expect(page.getByRole("button", { name: /Close voting now/ })).toHaveCount(0);
});

test("the organiser can close the vote and see the winner applied", async ({ page }) => {
  const state = { view: planned("m1") };
  await mockGroup(page, state);
  await page.goto(`/groups/${GID}?t=${ORGANISER}`);
  await page.getByRole("button", { name: "Close voting now and apply the winners" }).click();

  await expect.poll(() => state.bodies.close).toBe(true);
  const ballots = page.getByLabel("Ballots");
  await expect(ballots.getByText("Applied")).toBeVisible();
  await expect(ballots).toContainText("Johari Bazaar won");
  await expect(ballots.getByRole("radio").first()).toBeDisabled();
  await expect(page.getByRole("button", { name: /Close voting now/ })).toHaveCount(0);
});

test("a link that does not work says so instead of showing a broken page", async ({ page }) => {
  await mockBackend(page);
  await page.route(/\/api\/groups/, (route) => {
    if (route.request().url().includes("/events")) return route.fulfill({ status: 403, body: "" });
    return route.fulfill(json({ detail: "That link does not work for this group." }, 403));
  });
  await page.goto(`/groups/${GID}?t=forged`);
  await expect(page.getByRole("heading", { name: "Could not open the group" })).toBeVisible();
  await expect(page.getByText("This link does not work for this group.")).toBeVisible();

  await page.goto("/groups/someone-elses");
  await expect(page.getByText("This link is missing its key")).toBeVisible();
});
