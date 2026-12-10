import { useCallback, useRef, useState } from "react";
import { editTrip, undoTrip } from "../api";

const IDLE = { phase: "idle", rejection: null, error: null, ops: null };

/**
 * Edits to a finished plan. `run(ops)` sends them and moves through
 *   idle -> checking ("re-checking…") -> updated | rejected | error.
 * A rejected edit saved nothing: `rejection` holds the problems, the rule violations and the
 * suggested fixes, and `ops` the edit that was refused (so a fix can be sent together with it).
 * `onTrip` receives the updated trip so the page shows the recomputed times and checks.
 * `run` and `undo` also resolve to the outcome, for callers that report it themselves (the chat):
 * `{ ok: true, trip }` or `{ ok: false, rejection?, error }`.
 */
export function useTripEdits(tripId, onTrip) {
  const [state, setState] = useState(IDLE);
  const busy = useRef(false);

  const call = useCallback(
    async (send, ops, done) => {
      if (busy.current) return { ok: false, error: "Another change is still being checked." };
      busy.current = true;
      setState({ ...IDLE, phase: "checking" });
      try {
        const trip = await send();
        onTrip(trip);
        setState({ ...IDLE, phase: done });
        return { ok: true, trip };
      } catch (err) {
        if (err.status === 409 && err.body?.rejected) {
          setState({ ...IDLE, phase: "rejected", rejection: err.body, ops });
          return { ok: false, rejection: err.body, error: err.message };
        }
        setState({ ...IDLE, phase: "error", error: err.message });
        return { ok: false, error: err.message };
      } finally {
        busy.current = false;
      }
    },
    [onTrip],
  );

  const run = useCallback((ops) => call(() => editTrip(tripId, ops), ops, "updated"), [call, tripId]);
  const undo = useCallback(() => call(() => undoTrip(tripId), null, "undone"), [call, tripId]);
  const dismiss = useCallback(() => setState(IDLE), []);

  return { ...state, checking: state.phase === "checking", run, undo, dismiss };
}
