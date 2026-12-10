import { formatTime, parseDay } from "./format";

const clock = (t) => formatTime(t);

/**
 * What to tell the traveller about a place's opening hours on one date:
 * `{ kind: "open" | "closed" | "listed" | "unknown", text }`.
 * - open: weekly hours were read from the map data; `text` is that day's window(s).
 * - closed: the hours say it is closed that weekday.
 * - listed: the hours exist as text we could not read into a schedule; shown as written.
 * - unknown: nothing is known; the card links to a map search instead.
 * `place` is a PlaceSummary (opening_hours, opening_hours_raw, hours_confidence).
 */
export function hoursFor(place, date) {
  if (!place) return null;
  const windows = place.opening_hours?.windows;
  if (place.hours_confidence === "verified" && windows) {
    const weekday = (parseDay(date).getDay() + 6) % 7; // the API counts Monday as 0
    const today = windows.filter((w) => w.weekday === weekday);
    if (today.length === 0) return { kind: "closed", text: "Closed this day" };
    const spans = today.map((w) => {
      const wholeDay = w.open.startsWith("00:00") && w.close.startsWith("00:00") && w.close_next_day;
      return wholeDay ? "Open 24 hours" : `${clock(w.open)} – ${clock(w.close)}${w.close_next_day ? " (next day)" : ""}`;
    });
    return { kind: "open", text: spans.join(", ") };
  }
  // verified, but stored before hours were sent to the page: nothing reliable to show
  if (place.hours_confidence === "verified") return null;
  if (place.opening_hours_raw) return { kind: "listed", text: place.opening_hours_raw };
  if (place.hours_confidence === "open_access_assumed") return { kind: "unknown", text: "Open-access place, hours assumed" };
  return { kind: "unknown", text: "Opening hours not listed" };
}

/** A Google Maps search for the place, so the traveller can check its hours before going. */
export function mapsSearchUrl(place) {
  const query = [place.name, place.address].filter(Boolean).join(", ");
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
}
