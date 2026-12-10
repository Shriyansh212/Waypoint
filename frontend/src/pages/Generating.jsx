import { useEffect, useMemo } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Card, ErrorState, Page, SecondaryLink, Spinner } from "../components/ui";
import { useTripEvents } from "../hooks/useTripEvents";

// The graph's steps in the order they usually run. Events carry the node name; this adds a
// human label and lets us show steps that have not started yet as "waiting".
const STEPS = [
  { node: "transfers", label: "Planning travel between cities", optional: true },
  { node: "parse_request", label: "Understanding your request" },
  { node: "research", label: "Reading local guides" },
  { node: "find_places", label: "Finding places" },
  { node: "climate", label: "Checking the weather" },
  { node: "pick_places", label: "Choosing what to see" },
  { node: "choose_stay", label: "Choosing where to stay" },
  { node: "schedule", label: "Building the day-by-day schedule" },
  { node: "validate", label: "Checking opening hours and travel times" },
  { node: "drop_and_continue", label: "Adjusting the plan", optional: true },
  { node: "add_routes", label: "Drawing road routes" },
  { node: "write", label: "Writing tips" },
  { node: "photos", label: "Finding photos" },
];

const RANK = { done: 0, warning: 1, error: 2 };

// Fold the event log into one row per step: the latest run decides the state, its messages
// are kept so warnings stay visible. A multi-city trip's events are named "step@City"; they are
// grouped by city so cities planned side by side keep separate lists. Returns
// { group: { step: row } } where group "" holds the steps that belong to the whole trip.
function foldEvents(events) {
  const groups = {};
  for (const e of events) {
    if (e.node === "trip") continue;
    const [node, leg = ""] = e.node.split("@");
    const rows = (groups[leg] ??= {});
    let row = rows[node];
    if (e.phase === "start") {
      row = rows[node] = {
        state: "running",
        message: e.message,
        notes: [],
        runs: (row?.runs ?? 0) + 1,
      };
      continue;
    }
    row ??= rows[node] = { state: "running", message: e.message, notes: [], runs: 1 };
    const worst = row.state === "running" ? "done" : row.state;
    row.state = RANK[e.phase] > RANK[worst] ? e.phase : worst;
    row.message = e.message;
    if (e.phase !== "done") row.notes.push({ phase: e.phase, message: e.message });
  }
  return groups;
}

function StatusIcon({ state }) {
  if (state === "running") return <Spinner className="size-5" />;
  const styles = {
    done: "bg-emerald-500 text-white",
    warning: "bg-amber-400 text-white",
    error: "bg-red-500 text-white",
    waiting: "border-2 border-slate-200 bg-white",
  };
  const glyph = { done: "✓", warning: "!", error: "×", waiting: "" }[state];
  return (
    <span
      aria-hidden="true"
      className={`grid size-5 shrink-0 place-items-center rounded-full text-xs font-bold ${styles[state]}`}
    >
      {glyph}
    </span>
  );
}

const STATE_LABEL = {
  running: "In progress",
  done: "Done",
  warning: "Done with a note",
  error: "Failed",
  waiting: "Waiting",
};

function StepList({ rows, steps, finalStatus }) {
  return (
    <ol aria-label="Planning steps" className="divide-y divide-slate-100">
      {steps.map((step) => {
        const row = rows[step.node];
        // A step still "running" when the trip has ended will never finish.
        const state = finalStatus && row?.state === "running" ? "error" : (row?.state ?? "waiting");
        return (
          <li key={step.node} className="flex gap-3 py-3">
            <StatusIcon state={state} />
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline justify-between gap-3">
                <span className={`text-sm font-medium ${state === "waiting" ? "text-slate-400" : "text-slate-900"}`}>
                  {step.label}
                  {row?.runs > 1 && (
                    <span className="ml-2 text-xs font-normal text-slate-500">(run {row.runs})</span>
                  )}
                </span>
                <span className="sr-only">{STATE_LABEL[state]}</span>
              </div>
              {row && (
                <p
                  className={`mt-0.5 text-sm ${
                    state === "error" ? "text-red-700" : state === "warning" ? "text-amber-800" : "text-slate-600"
                  }`}
                >
                  {row.message}
                </p>
              )}
              {row?.notes.length > 1 &&
                row.notes.slice(0, -1).map((n, i) => (
                  <p key={i} className="mt-0.5 text-xs text-amber-800">
                    {n.message}
                  </p>
                ))}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export default function Generating() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { events, connection, finalStatus } = useTripEvents(id);
  const groups = useMemo(() => foldEvents(events), [events]);
  const top = groups[""] ?? {};
  const cities = Object.keys(groups).filter((g) => g);

  // The plan is ready (or needs attention): the itinerary page shows both.
  useEffect(() => {
    if (finalStatus === "complete" || finalStatus === "needs_user_input") {
      const timer = setTimeout(() => navigate(`/trips/${id}`, { replace: true }), 600);
      return () => clearTimeout(timer);
    }
  }, [finalStatus, id, navigate]);

  const failedEvent = [...events].reverse().find((e) => e.phase === "error");

  return (
    <Page>
      <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
        {finalStatus === "failed" ? "We could not plan this trip" : "Planning your trip"}
      </h1>
      <p className="mt-1 text-sm text-slate-600">
        {finalStatus
          ? finalStatus === "failed"
            ? "Something stopped the plan before it was finished."
            : "Your plan is ready. Opening it now…"
          : "This usually takes a minute or two. You can leave this page open or come back later."}
      </p>

      {connection === "offline" && !finalStatus && (
        <div
          role="alert"
          className="mt-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-900"
        >
          We cannot reach the server right now. Your trip may still be planning, and it will be
          under My trips when it is done. Check your connection, then{" "}
          <button type="button" onClick={() => window.location.reload()} className="font-medium underline">
            Reload
          </button>
          .
        </div>
      )}

      {connection === "reconnecting" && !finalStatus && (
        <div
          role="status"
          className="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          Connection lost. Reconnecting… your trip keeps planning in the background.
        </div>
      )}

      {cities.length === 0 ? (
        <Card className="mt-6">
          <StepList
            rows={top}
            steps={STEPS.filter((s) => !s.optional || top[s.node])}
            finalStatus={finalStatus}
          />
        </Card>
      ) : (
        <>
          <Card title="Travel between cities" className="mt-6">
            <StepList
              rows={top}
              steps={STEPS.filter((s) => ["transfers", "photos"].includes(s.node) && (s.node === "transfers" || top[s.node]))}
              finalStatus={finalStatus}
            />
          </Card>
          {cities.map((city) => (
            <Card key={city} title={city} className="mt-4">
              <StepList
                rows={groups[city]}
                steps={STEPS.filter(
                  (s) => !["transfers", "photos"].includes(s.node) && (!s.optional || groups[city][s.node]),
                )}
                finalStatus={finalStatus}
              />
            </Card>
          ))}
        </>
      )}

      {finalStatus === "failed" && (
        <ErrorState
          className="mt-6"
          title="Planning failed"
          message={failedEvent?.message ?? "Something went wrong while planning."}
          action={<SecondaryLink to="/">Try again</SecondaryLink>}
        />
      )}
    </Page>
  );
}
