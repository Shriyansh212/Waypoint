// Thin client for our backend. The browser never talks to Geoapify or any provider directly.

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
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

async function request(path, { signal, ...options } = {}) {
  let res;
  try {
    res = await fetch(path, {
      signal,
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch (err) {
    if (err.name === "AbortError") throw err;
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
    throw new ApiError(describe(body?.detail) ?? fallback, res.status);
  }
  return body;
}

const qs = (params) => new URLSearchParams(params).toString();

export const searchCities = (q, signal) => request(`/api/places/cities?${qs({ q })}`, { signal });

export const searchPlaces = (q, lat, lon, signal) =>
  request(`/api/places/search?${qs({ q, lat, lon })}`, { signal });

export const createTrip = (body) =>
  request("/api/trips", { method: "POST", body: JSON.stringify(body) });

export const getTrip = (id, signal) => request(`/api/trips/${encodeURIComponent(id)}`, { signal });

export const shareTrip = (id) =>
  request(`/api/trips/${encodeURIComponent(id)}/share`, { method: "POST" });

export const unshareTrip = async (id) => {
  const res = await fetch(`/api/trips/${encodeURIComponent(id)}/share`, { method: "DELETE" }).catch(
    () => null,
  );
  if (!res || !res.ok) throw new ApiError("Could not turn the link off. Try again.", res?.status ?? 0);
};

export const getSharedTrip = (shareId, signal) =>
  request(`/api/shared/${encodeURIComponent(shareId)}`, { signal });

/**
 * Ask the trip assistant. The answer arrives as Server-Sent Events over a POST, so this reads
 * the response stream itself (EventSource can only GET). `onEvent(name, data)` is called for
 * "tool", "delta", "sources", "done" and "error".
 */
export async function streamChat(tripId, message, history, onEvent, signal) {
  let res;
  try {
    res = await fetch(`/api/trips/${encodeURIComponent(tripId)}/chat`, {
      method: "POST",
      signal,
      headers: { "Content-Type": "application/json" },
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
