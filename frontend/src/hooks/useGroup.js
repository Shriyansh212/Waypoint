import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getGroup, groupEventsUrl } from "../api";

// What the server announces. Each is a hint that something changed, so the page re-reads the group.
const KINDS = [
  "joined",
  "submitted",
  "planning",
  "planned",
  "plan_failed",
  "voted",
  "ballot_closed",
  "plan_updated",
  "invite_rotated",
];
const FEED_LENGTH = 6;

const storageKey = (id) => `waypoint.group.${id}`;

/** The member's token: from the link (?t=), else the one remembered in this browser. */
export function rememberedToken(id, fromLink) {
  try {
    if (fromLink) localStorage.setItem(storageKey(id), fromLink);
    return fromLink || localStorage.getItem(storageKey(id)) || "";
  } catch {
    return fromLink || ""; // storage blocked: the link still works for this visit
  }
}

/**
 * A group, kept live. Loads it, subscribes to its Server-Sent Events and re-reads it whenever
 * someone joins, submits or votes. EventSource reconnects by itself (sending Last-Event-ID),
 * so a dropped connection costs nothing but a moment.
 *
 * Returns { group, error, loading, feed, live, apply, reload }:
 *   feed   the latest announcements, newest first, e.g. "Ben joined"
 *   apply  put a group object the server just returned (after a save or a vote) straight in
 */
export function useGroup(id, token) {
  const [group, setGroup] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [feed, setFeed] = useState([]);
  const [live, setLive] = useState(false);
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const ticket = ++latest.current;
    try {
      const next = await getGroup(id, token);
      if (ticket === latest.current) {
        setGroup(next);
        setError(null);
      }
    } catch (err) {
      if (ticket === latest.current) {
        setError(err instanceof ApiError ? err : new ApiError("Could not load the group.", 0));
      }
    } finally {
      if (ticket === latest.current) setLoading(false);
    }
  }, [id, token]);

  useEffect(() => {
    if (!token) return undefined;
    const first = setTimeout(reload, 0); // after the effect, so the load is not part of it
    const source = new EventSource(groupEventsUrl(id, token));
    source.onopen = () => setLive(true);
    source.onerror = () => setLive(false);
    for (const kind of KINDS) {
      source.addEventListener(kind, (message) => {
        const event = JSON.parse(message.data);
        setFeed((current) =>
          current.some((e) => e.seq === event.seq)
            ? current
            : [event, ...current].sort((a, b) => b.seq - a.seq).slice(0, FEED_LENGTH),
        );
        reload();
      });
    }
    return () => {
      clearTimeout(first);
      source.close();
    };
  }, [id, token, reload]);

  const apply = useCallback((next) => {
    latest.current++; // an older read still in flight must not overwrite this
    setGroup(next);
  }, []);

  return { group, error, loading: Boolean(token) && loading, feed, live, apply, reload };
}
