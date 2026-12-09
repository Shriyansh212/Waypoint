import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import { getTrip } from "../api";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingPage,
  Page,
  PrimaryButton,
  SecondaryButton,
  SecondaryLink,
} from "../components/ui";
import DayTimeline from "../components/itinerary/DayTimeline";
import {
  ChecksPanel,
  ClimateCard,
  CostCard,
  LocalNotes,
  Sources,
  StayCard,
} from "../components/itinerary/SidePanels";
import TripMap from "../components/itinerary/TripMap";
import { formatDay } from "../lib/format";

const index = (list, key) => Object.fromEntries(list.map((x) => [x[key], x]));

function useTrip(id) {
  const [state, setState] = useState({ phase: "loading", trip: null, error: null });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    getTrip(id, controller.signal)
      .then((trip) => setState({ phase: "ready", trip, error: null }))
      .catch((error) => {
        if (error.name !== "AbortError") setState({ phase: "error", trip: null, error });
      });
    return () => controller.abort();
  }, [id, attempt]);

  const retry = useCallback(() => {
    setState({ phase: "loading", trip: null, error: null });
    setAttempt((n) => n + 1);
  }, []);
  return { ...state, retry };
}

export default function Itinerary() {
  const { id } = useParams();
  const { phase, trip, error, retry } = useTrip(id);

  if (phase === "loading") {
    return (
      <Page wide>
        <LoadingPage label="Loading your trip…" />
      </Page>
    );
  }
  if (phase === "error") {
    return (
      <Page wide>
        <ErrorState
          title={error.status === 404 ? "We could not find this trip" : "We could not load this trip"}
          message={error.message}
          action={
            <>
              {error.status !== 404 && <PrimaryButton onClick={retry}>Try again</PrimaryButton>}
              <SecondaryLink to="/">Plan a new trip</SecondaryLink>
            </>
          }
        />
      </Page>
    );
  }
  if (trip.status === "running") return <Navigate to={`/trips/${id}/generating`} replace />;
  if (trip.status === "failed" || !trip.result) {
    return (
      <Page wide>
        <ErrorState
          title="This trip could not be planned"
          message={trip.error ?? "Planning stopped before a plan was ready."}
          action={<SecondaryLink to="/">Plan a new trip</SecondaryLink>}
        />
      </Page>
    );
  }
  return <TripView trip={trip} />;
}

function TripView({ trip }) {
  const { result, request } = trip;
  const days = result.days;
  const [dayIndex, setDayIndex] = useState(() => Math.max(0, days.findIndex((d) => d.stops.length)));
  const [selectedId, setSelectedId] = useState(null);

  const placesById = useMemo(() => index(result.places, "id"), [result.places]);
  const entriesById = useMemo(() => index(result.shortlist, "place_id"), [result.shortlist]);
  const scheduledEntries = useMemo(() => {
    const ids = new Set(days.flatMap((d) => d.stops.map((s) => s.place_id)));
    return Object.fromEntries(Object.entries(entriesById).filter(([pid]) => ids.has(pid)));
  }, [days, entriesById]);

  const day = days[dayIndex];
  const hasStops = days.some((d) => d.stops.length > 0);
  const errors = result.checks.items.filter((i) => i.severity === "error");

  const mapStops = (day?.stops ?? [])
    .map((s, i) => ({ id: s.place_id, number: i + 1, ...placesById[s.place_id] }))
    .filter((s) => s.lat != null)
    .map((s) => ({ id: s.id, number: s.number, name: s.name, lat: s.lat, lon: s.lon }));
  const hotel = result.stay && { name: result.stay.hotel.name, lat: result.stay.lat, lon: result.stay.lon };

  const select = (pid) => {
    setSelectedId(pid);
    document.getElementById(`stop-${pid}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const left = Object.values(result.dropped).map((d) => ({
    name: entriesById[d.place_id]?.name ?? d.place_id,
    reason:
      d.reason === "closed_all_days"
        ? "closed on every day of your trip"
        : "did not fit in the schedule",
    mustDo: d.must_do,
  }));

  return (
    <Page wide>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-900">
            {result.city ?? request.destination ?? "Your trip"}
          </h1>
          <p className="mt-1 text-slate-600">
            {formatDay(request.start_date, { month: "short", day: "numeric" })} –{" "}
            {formatDay(request.end_date, { month: "short", day: "numeric", year: "numeric" })} ·{" "}
            {days.length} day{days.length === 1 ? "" : "s"} · {request.travellers} traveller
            {request.travellers === 1 ? "" : "s"}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {request.pace && <Badge tone="slate">{request.pace} pace</Badge>}
          <Badge tone="sky">costs are estimates</Badge>
        </div>
      </div>

      {trip.status === "needs_user_input" && (
        <ErrorState
          className="mb-6 text-left"
          title="This plan needs your attention"
          message={
            errors.length
              ? errors.map((e) => e.message).join(" ")
              : "Some of your requests could not be met."
          }
          action={<SecondaryLink to="/">Change my trip</SecondaryLink>}
        />
      )}

      {result.unmatched_must_dos.length > 0 && (
        <div role="status" className="mb-6 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          We could not find: {result.unmatched_must_dos.join(", ")}. They are not in the plan.
        </div>
      )}

      {!hasStops ? (
        <EmptyState
          title="No stops could be scheduled"
          message="Nothing fit within your dates and pace. Try more days, a different pace or other interests."
          action={<SecondaryLink to="/">Change my trip</SecondaryLink>}
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <div>
            <div role="tablist" aria-label="Days" className="mb-4 flex gap-2 overflow-x-auto pb-1">
              {days.map((d, i) => (
                <button
                  key={d.date}
                  role="tab"
                  aria-selected={i === dayIndex}
                  onClick={() => {
                    setDayIndex(i);
                    setSelectedId(null);
                  }}
                  className={`shrink-0 rounded-lg border px-3 py-2 text-left text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 ${
                    i === dayIndex
                      ? "border-sky-600 bg-sky-600 text-white"
                      : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  <div className="font-medium">Day {i + 1}</div>
                  <div className={`text-xs ${i === dayIndex ? "text-sky-100" : "text-slate-500"}`}>
                    {formatDay(d.date)} · {d.stops.length} stop{d.stops.length === 1 ? "" : "s"}
                  </div>
                </button>
              ))}
            </div>
            <div role="tabpanel">
              {day.stops.length === 0 ? (
                <EmptyState
                  title="A free day"
                  message="Nothing is planned for this day. Places that were open elsewhere in your trip are on the other days."
                />
              ) : (
                <DayTimeline
                  day={day}
                  intro={result.texts?.day_intros?.[`day:${day.date}`]}
                  placesById={placesById}
                  entriesById={entriesById}
                  tips={result.texts?.place_tips ?? {}}
                  selectedId={selectedId}
                  onSelect={select}
                />
              )}
            </div>
          </div>

          <div className="lg:sticky lg:top-4 lg:self-start">
            <TripMap hotel={hotel} stops={mapStops} route={day.route} selectedId={selectedId} onSelect={select} />
            {day.route && (
              <p className="mt-2 text-xs text-slate-500">
                Road route for the day: {(day.route.distance_m / 1000).toFixed(1)} km, about{" "}
                {Math.round(day.route.duration_min)} min of driving.
              </p>
            )}
          </div>
        </div>
      )}

      {left.length > 0 && (
        <section className="mt-6 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700">
          <h2 className="font-medium text-slate-900">Left out</h2>
          <ul className="mt-1 list-disc pl-5">
            {left.map((l) => (
              <li key={l.name}>
                {l.name}
                {l.mustDo && " (a must-do)"}: {l.reason}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="mt-8 grid gap-6 md:grid-cols-2 xl:grid-cols-3">
        <ChecksPanel checks={result.checks} request={request} />
        <StayCard stay={result.stay} />
        <ClimateCard climate={result.climate} />
        <CostCard result={result} request={request} stopsById={scheduledEntries} />
        <LocalNotes brief={result.brief} />
      </div>

      <Sources sources={result.sources} />

      <div className="mt-6 flex gap-3">
        <SecondaryButton onClick={() => window.print()}>Print</SecondaryButton>
        <Link to="/" className="self-center text-sm text-sky-700 hover:underline">
          Plan another trip
        </Link>
      </div>
    </Page>
  );
}
