import { useEffect, useState } from "react";
import { apiUrl, getTrip } from "../api";

const TERMINAL = ["complete", "needs_user_input", "failed"];
const POLL_MS = 3000;
// After this many failed polls in a row (about 15 s of silence on top of a dead stream) the page
// stops saying "reconnecting" and tells the traveller what they can do.
const OFFLINE_AFTER = 5;

/**
 * Subscribes to a trip's progress events.
 *
 * The server replays every stored event first, so a page refresh shows the full history. If the
 * connection drops, EventSource reconnects by itself and sends Last-Event-ID so the server
 * resumes where we stopped; events are also de-duplicated by seq. While the stream is down we
 * poll the trip document, so a proxy that kills long requests cannot leave us waiting forever.
 *
 * Returns { events, connection, finalStatus }:
 *   connection:  "connecting" | "live" | "reconnecting" | "offline" (stream and polling both fail)
 *   finalStatus: null until the trip ends, then "complete" | "needs_user_input" | "failed"
 */
export function useTripEvents(tripId) {
  const [events, setEvents] = useState([]);
  const [connection, setConnection] = useState("connecting");
  const [finalStatus, setFinalStatus] = useState(null);

  useEffect(() => {
    let closed = false;
    let pollTimer = null;
    const source = new EventSource(apiUrl(`/api/trips/${encodeURIComponent(tripId)}/events`));

    const finish = (status) => {
      if (closed) return;
      closed = true;
      source.close();
      clearTimeout(pollTimer);
      setFinalStatus(status);
    };

    let failures = 0;
    const poll = async () => {
      if (closed) return;
      try {
        const trip = await getTrip(tripId);
        failures = 0;
        setConnection((c) => (c === "offline" ? "reconnecting" : c));
        if (TERMINAL.includes(trip.status)) return finish(trip.status);
      } catch (err) {
        if (err.status === 404) return finish("failed");
        failures += 1;
        if (failures >= OFFLINE_AFTER && !closed) setConnection("offline");
      }
      pollTimer = setTimeout(poll, POLL_MS);
    };

    source.onopen = () => {
      clearTimeout(pollTimer);
      pollTimer = null;
      failures = 0;
      setConnection("live");
    };
    source.addEventListener("progress", (message) => {
      const event = JSON.parse(message.data);
      setEvents((current) =>
        current.some((e) => e.seq === event.seq)
          ? current
          : [...current, event].sort((a, b) => a.seq - b.seq),
      );
    });
    source.addEventListener("end", (message) => finish(JSON.parse(message.data).status));
    source.onerror = () => {
      if (closed) return;
      setConnection((c) => (c === "offline" ? c : "reconnecting"));
      if (!pollTimer) pollTimer = setTimeout(poll, POLL_MS);
    };

    return () => {
      closed = true;
      source.close();
      clearTimeout(pollTimer);
    };
  }, [tripId]);

  return { events, connection, finalStatus };
}
