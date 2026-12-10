// Thin client for our backend. The browser never talks to Geoapify or any provider directly.

// Where the backend lives. Empty in development (same origin, through the Vite proxy); in
// production it is the Render address, baked in at build time from VITE_API_BASE_URL.
// Tolerates a value pasted as a markdown link, "[https://x](https://x)", which is easy to do from
// chat or docs and otherwise turns every request into a broken relative path.
export function cleanBaseUrl(raw) {
  const text = String(raw ?? "").trim();
  const link = /\((https?:\/\/[^)\s]+)\)/.exec(text);
  const url = link ? link[1] : text;
  return /^https?:\/\/[^\s[\]()]+$/.test(url) ? url.replace(/\/+$/, "") : "";
}
const BASE = cleanBaseUrl(import.meta.env.VITE_API_BASE_URL);
export const apiUrl = (path) => `${BASE}${path}`;

export class ApiError extends Error {
  constructor(message, status, body = null) {
    super(message);
    this.status = status;
    this.body = body; // the parsed JSON error body, e.g. an edit rejection with its fixes
  }
}

function describe(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{ loc: [...], msg: "..." }]
    return detail
      .map((d) => {
        const field = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
        const msg = String(d.msg ?? "").replace(/^Value error, /, "");
        return field && !msg.toLowerCase().includes(field) ? `${field}: ${msg}` : msg;
      })
      .join("; ");
  }
  return null;
}

// A free Render instance sleeps and takes up to a minute to wake. While it does, requests fail
// at the network level (its wake-up page carries no CORS headers) or return 502/503/504. Reads
// are safe to repeat, so they wait it out; writes are never repeated.
const WAKE_DELAYS_MS = [1500, 3000, 5000, 5000, 8000, 8000, 10000, 10000];
const wakingStatus = (status) => status === 502 || status === 503 || status === 504;
const sleep = (ms, signal) =>
  new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    });
  });

// The session lives in an httpOnly cookie the page cannot read; `credentials: "include"` sends it.
// Writes also carry a custom header, which a form on another site cannot add: the server refuses
// a cookie-authenticated write without it (cross-site request forgery protection).
const CSRF = { "X-Waypoint": "1" };

async function fetchWithWake(url, { signal, patient, ...options }) {
  for (let attempt = 0; ; attempt++) {
    let res = null;
    try {
      res = await fetch(url, { signal, credentials: "include", ...options });
    } catch (err) {
      if (err.name === "AbortError") throw err;
    }
    const waking = res === null || wakingStatus(res.status);
    if (!waking || !patient || attempt >= WAKE_DELAYS_MS.length) return res;
    await sleep(WAKE_DELAYS_MS[attempt], signal);
  }
}

async function request(path, { signal, patient = false, ...options } = {}) {
  const res = await fetchWithWake(apiUrl(path), {
    signal,
    patient: patient && (options.method ?? "GET") === "GET",
    headers: { "Content-Type": "application/json", ...CSRF },
    ...options,
  });
  if (res === null) {
    throw new ApiError("Cannot reach the server. Check your connection and try again.", 0);
  }
  let body = null;
  try {
    body = await res.json();
  } catch {
    // not JSON (e.g. a proxy error page): fall through to the generic message
  }
  if (!res.ok) {
    const fallback =
      res.status === 404 ? "Not found." : `The server returned an error (${res.status}).`;
    throw new ApiError(describe(body?.detail) ?? fallback, res.status, body);
  }
  if (body === null) {
    // 200 but not JSON: the request went to a host that is not our API (typically the frontend
    // itself, when VITE_API_BASE_URL was not set at build time).
    throw new ApiError("The server sent an unexpected response. Is the API address set?", 0);
  }
  return body;
}

const qs = (params) => new URLSearchParams(params).toString();

// A member of a group trip edits it with the group's token instead of an account. The group page
// remembers which token belongs to which trip when it opens the itinerary.
const tripGroupKey = (tripId) => `waypoint.tripgroup.${tripId}`;
export function rememberGroupForTrip(tripId, token) {
  try {
    localStorage.setItem(tripGroupKey(tripId), token);
  } catch {
    // storage blocked: the member just cannot edit from the itinerary page
  }
}
function groupTokenFor(tripId) {
  try {
    return localStorage.getItem(tripGroupKey(tripId));
  } catch {
    return null;
  }
}
const withGroup = (path, tripId) => {
  const token = groupTokenFor(tripId);
  if (!token) return path;
  return `${path}${path.includes("?") ? "&" : "?"}group_token=${encodeURIComponent(token)}`;
};
const tripPath = (id, rest = "") => withGroup(`/api/trips/${encodeURIComponent(id)}${rest}`, id);

export const searchCities = (q, signal) => request(`/api/places/cities?${qs({ q })}`, { signal });

export const searchPlaces = (q, lat, lon, signal) =>
  request(`/api/places/search?${qs({ q, lat, lon })}`, { signal });

export const createTrip = (body) =>
  request("/api/trips", { method: "POST", body: JSON.stringify(body) });

export const getTrip = (id, signal) =>
  request(tripPath(id), { signal, patient: true });

/** Move, remove or pin stops. Resolves to the updated trip; a plan that cannot hold the change
 *  rejects with an ApiError (status 409) whose `body.rejected` is true and which lists
 *  `problems`, `violations` and `suggestions`. Nothing is saved in that case. */
export const editTrip = (id, operations) =>
  request(tripPath(id, "/items"), {
    method: "PATCH",
    body: JSON.stringify({ operations }),
  });

/** Go back to the plan as it was before the latest edit. Resolves to the restored trip. */
export const undoTrip = (id) =>
  request(tripPath(id, "/undo"), { method: "POST" });

/** Look at the forecast for this trip (the server reuses a check from the last few hours unless
 *  `force`). Resolves to the trip with `weather`, possibly holding a swap proposal. */
export const checkWeather = (id, force = false) =>
  request(tripPath(id, `/weather/check?force=${force}`), { method: "POST" });

/** Reject the current swap proposal. Resolves to the trip. */
export const dismissWeather = (id) =>
  request(tripPath(id, "/weather/dismiss"), { method: "POST" });

export const shareTrip = (id) =>
  request(`/api/trips/${encodeURIComponent(id)}/share`, { method: "POST" });

export const unshareTrip = async (id) => {
  const res = await fetch(withGroup(apiUrl(`/api/trips/${encodeURIComponent(id)}/share`), id), {
    method: "DELETE",
    credentials: "include",
    headers: CSRF,
  }).catch(() => null);
  if (!res || !res.ok) throw new ApiError("Could not turn the link off. Try again.", res?.status ?? 0);
};

export const getSharedTrip = (shareId, signal) =>
  request(`/api/shared/${encodeURIComponent(shareId)}`, { signal, patient: true });

/**
 * Ask the trip assistant. The answer arrives as Server-Sent Events over a POST, so this reads
 * the response stream itself (EventSource can only GET). `onEvent(name, data)` is called for
 * "tool", "delta", "sources", "done" and "error".
 */
export async function streamChat(tripId, message, history, onEvent, signal) {
  let res;
  try {
    res = await fetch(apiUrl(`/api/trips/${encodeURIComponent(tripId)}/chat`), {
      method: "POST",
      signal,
      credentials: "include",
      headers: { "Content-Type": "application/json", ...CSRF },
      body: JSON.stringify({ message, history }),
    });
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new ApiError("Cannot reach the server. Check your connection and try again.", 0);
  }
  if (!res.ok) {
    let detail = null;
    try {
      detail = describe((await res.json()).detail);
    } catch {
      // not JSON
    }
    throw new ApiError(detail ?? `The server returned an error (${res.status}).`, res.status);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let name = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) name = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent(name, JSON.parse(data));
    }
  }
}

/**
 * Is the backend awake? One cheap GET /health. Resolves true when the API and its database
 * answer, false otherwise. Calling it on the landing page also starts waking a sleeping host.
 */
export async function pingBackend(signal) {
  try {
    const res = await fetch(apiUrl("/health"), { signal });
    // The frontend host answers unknown paths with index.html and a 200, so check the body.
    return res.ok && (await res.json()).status === "ok";
  } catch {
    return false;
  }
}

/** Static demo trips are files on the frontend host, so they never wait for the backend. */
const staticJson = async (path, signal) => {
  let res;
  try {
    res = await fetch(path, { signal });
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new ApiError("Could not load it. Check your connection.", 0);
  }
  // A missing file is answered with index.html (the single-page-app fallback), not a 404, so
  // anything that does not parse as JSON means "not there".
  try {
    if (res.ok) return await res.json();
  } catch {
    // fall through
  }
  throw new ApiError("Not found.", 404);
};
export const getDemoIndex = (signal) => staticJson("/demo-data/index.json", signal);
export const getDemoTrip = (slug, signal) =>
  staticJson(`/demo-data/${encodeURIComponent(slug)}.json`, signal);

/**
 * Poll /health until the backend answers, up to `timeoutMs` (a cold free instance needs up to
 * about a minute). Resolves true when it is up, false on timeout or abort.
 */
export async function waitForBackend({ signal, timeoutMs = 120000, onFirstFailure } = {}) {
  const deadline = Date.now() + timeoutMs;
  let failed = false;
  while (!signal?.aborted) {
    if (await pingBackend(signal)) return true;
    if (!failed) {
      failed = true;
      onFirstFailure?.();
    }
    if (Date.now() >= deadline) return false;
    try {
      await sleep(3000, signal);
    } catch {
      return false;
    }
  }
  return false;
}

// ---- Group trips (Phase 10.5) ---------------------------------------------------------------
// Members have no accounts: every call carries a signed token (`?token=`) that came from an
// invite link or from creating/joining the group.
const groupPath = (id, rest = "", token) =>
  `/api/groups/${encodeURIComponent(id)}${rest}?${qs({ token })}`;

export const createGroup = (body) =>
  request("/api/groups", { method: "POST", body: JSON.stringify(body) });

export const joinGroup = (token, name) =>
  request("/api/groups/join", { method: "POST", body: JSON.stringify({ token, name }) });

export const getGroup = (id, token, signal) =>
  request(groupPath(id, "", token), { signal, patient: true });

export const saveProfile = (id, token, profile) =>
  request(groupPath(id, "/profile", token), { method: "POST", body: JSON.stringify(profile) });

export const planGroup = (id, token) =>
  request(groupPath(id, "/plan", token), { method: "POST" });

export const voteOnBallot = (id, token, ballotId, placeId) =>
  request(groupPath(id, `/ballots/${encodeURIComponent(ballotId)}/vote`, token), {
    method: "POST",
    body: JSON.stringify({ place_id: placeId }),
  });

export const closeVotes = (id, token) =>
  request(groupPath(id, "/votes/close", token), { method: "POST" });

export const rotateInvite = (id, token) =>
  request(groupPath(id, "/invite/rotate", token), { method: "POST" });

export const groupEventsUrl = (id, token) => apiUrl(groupPath(id, "/events", token));

// ---- Accounts (Phase 10.6) ------------------------------------------------------------------

export const getAuthConfig = () => request("/api/auth/config");

/** Who is signed in (or null) and how many trip generations are left today. */
export const getMe = (signal) => request("/api/me", { signal });

/** Trade the credential Google's button returned for a session cookie. Resolves to Me. */
export const signInWithGoogle = (credential) =>
  request("/api/auth/google", { method: "POST", body: JSON.stringify({ credential }) });

export const signOut = async () => {
  const res = await fetch(apiUrl("/api/auth/logout"), {
    method: "POST",
    credentials: "include",
    headers: CSRF,
  }).catch(() => null);
  if (!res || !res.ok) throw new ApiError("Could not sign out. Try again.", res?.status ?? 0);
};

export const getMyTrips = (signal) => request("/api/me/trips", { signal });

/** Take a trip nobody owns (planned before accounts existed). Resolves to the trip. */
export const claimTrip = (id) =>
  request(`/api/trips/${encodeURIComponent(id)}/claim`, { method: "POST" });
