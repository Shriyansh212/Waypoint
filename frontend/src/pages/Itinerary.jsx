import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, Navigate, useParams } from "react-router-dom";
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  pointerWithin,
  useDroppable,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import {
  checkWeather,
  dismissWeather,
  getDemoTrip,
  getSharedTrip,
  getTrip,
  apiUrl,
} from "../api";
import {
  Badge,
  EmptyState,
  ErrorState,
  LoadingPage,
  Page,
  PrimaryButton,
  SecondaryAnchor,
  SecondaryButton,
  SecondaryLink,
} from "../components/ui";
import ChatPanel from "../components/ChatPanel";
import DayTimeline from "../components/itinerary/DayTimeline";
import TransferCard from "../components/itinerary/TransferCard";
import { explainEmptyDay } from "../lib/emptyDay";
import ShareControls from "../components/itinerary/ShareControls";
import EditStatus from "../components/itinerary/EditStatus";
import WeatherBanner from "../components/itinerary/WeatherBanner";
import {
  ChecksPanel,
  ClimateCard,
  CostCard,
  LocalNotes,
  Sources,
  StayCard,
} from "../components/itinerary/SidePanels";
import TripMap from "../components/itinerary/TripMap";
import { daysBetween, formatDay } from "../lib/format";
import { useTripEdits } from "../hooks/useTripEdits";

const index = (list, key) => Object.fromEntries(list.map((x) => [x[key], x]));

// A card dropped on a day tab moves there; dropped on another card it takes that card's place.
const collide = (args) => {
  const within = pointerWithin(args);
  return within.length ? within : closestCenter(args);
};

/** A day tab that is also a drop target for dragged stops. */
function DayTab({ number, disabled, active, onClick, children }) {
  const { setNodeRef, isOver } = useDroppable({ id: `day:${number}`, disabled });
  return (
    <button
      ref={setNodeRef}
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`min-w-[5.5rem] flex-1 rounded-lg border px-3 py-2 text-left text-sm sm:w-36 sm:flex-none focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 ${
        active
          ? "border-sky-600 bg-sky-600 text-white"
          : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
      } ${isOver ? "ring-2 ring-amber-400" : ""}`}
    >
      {children}
    </button>
  );
}

function useLoad(load, key) {
  const [state, setState] = useState({ phase: "loading", data: null, error: null });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    load(key, controller.signal)
      .then((data) => setState({ phase: "ready", data, error: null }))
      .catch((error) => {
        if (error.name !== "AbortError") setState({ phase: "error", data: null, error });
      });
    return () => controller.abort();
  }, [load, key, attempt]);

  const retry = useCallback(() => {
    setState({ phase: "loading", data: null, error: null });
    setAttempt((n) => n + 1);
  }, []);
  return { ...state, retry };
}

/** The owner's view: /trips/:id. Can share and can go back to change the trip. */
export default function Itinerary() {
  const { id } = useParams();
  const { phase, data: trip, error, retry } = useLoad(getTrip, id);

  if (phase === "loading") return <Loading />;
  if (phase === "error") return <LoadFailed error={error} retry={retry} what="trip" />;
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
  return <TripView trip={trip} tripId={id} pdfPath={`/api/trips/${encodeURIComponent(id)}/pdf`} />;
}

/** A share link: /s/:shareId. Read-only, so no sharing controls and no "change my trip". */
export function SharedItinerary() {
  const { shareId } = useParams();
  const { phase, data: trip, error, retry } = useLoad(getSharedTrip, shareId);

  if (phase === "loading") return <Loading />;
  if (phase === "error") return <LoadFailed error={error} retry={retry} what="itinerary" />;
  return (
    <TripView
      trip={trip}
      readOnly
      pdfPath={`/api/shared/${encodeURIComponent(shareId)}/pdf`}
    />
  );
}

/** A saved example trip: /demo/:slug. A static file, so it opens even if the API is asleep. */
export function DemoItinerary() {
  const { slug } = useParams();
  const { phase, data: trip, error, retry } = useLoad(getDemoTrip, slug);

  if (phase === "loading") return <Loading />;
  if (phase === "error") return <LoadFailed error={error} retry={retry} what="example trip" />;
  return (
    <TripView
      trip={trip}
      readOnly
      banner="This is a saved example trip. Plan your own and it is checked the same way."
    />
  );
}

function Loading() {
  return (
    <Page wide>
      <LoadingPage label="Loading your trip…" />
    </Page>
  );
}

function LoadFailed({ error, retry, what }) {
  const gone = error.status === 404;
  return (
    <Page wide>
      <ErrorState
        title={gone ? `We could not find this ${what}` : `We could not load this ${what}`}
        message={error.message}
        action={
          <>
            {!gone && <PrimaryButton onClick={retry}>Try again</PrimaryButton>}
            <SecondaryLink to="/">Plan a new trip</SecondaryLink>
          </>
        }
      />
    </Page>
  );
}

/** Shown to someone looking at a trip they may not change: why. */
function ViewerNotice() {
  return (
    <div
      role="status"
      className="mb-6 rounded-lg border border-sky-200 bg-sky-50 px-4 py-2 text-sm text-sky-900"
    >
      You are viewing this trip. Only the browser that planned it, or a member of its group, can
      change it.
    </div>
  );
}

const PHOTO_RETRIES = 3;
const PHOTO_RETRY_MS = 20000;

/** Stops of the plan that have no photo yet. */
function lacksPhotos(result) {
  const planned = new Set((result?.days ?? []).flatMap((d) => d.stops.map((s) => s.place_id)));
  return (result?.places ?? []).some((p) => planned.has(p.id) && !p.photo);
}

/** Copy photos the server found since the page loaded onto the trip we show, touching nothing else. */
function withNewPhotos(shown, fresh) {
  const fill = (mine, theirs) => {
    const found = new Map((theirs?.places ?? []).filter((p) => p.photo).map((p) => [p.id, p.photo]));
    return {
      ...mine,
      places: (mine.places ?? []).map((p) => (!p.photo && found.has(p.id) ? { ...p, photo: found.get(p.id) } : p)),
    };
  };
  const next = fill(shown, fresh);
  if (shown.legs?.length) next.legs = shown.legs.map((leg, i) => fill(leg, fresh?.legs?.[i]));
  return next;
}

function TripView({ trip: loaded, tripId, readOnly = false, banner, pdfPath }) {
  // The page owns the trip so an edit can replace it with the re-checked plan.
  const [trip, setTrip] = useState(loaded);
  const { result: whole, request } = trip;
  // Only the owner (or a member of the group it was planned for) may change a trip.
  const mayEdit = !readOnly && trip.can_edit === true;
  const editable = mayEdit && trip.editable === true;
  const edits = useTripEdits(tripId, setTrip);
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
  // A multi-city trip carries one complete result per city; the top level is the merged view.
  // Everything per-city (days, map, stay, weather, tips) reads the selected city's result,
  // everything about the whole trip (checks, cost, sources) reads the merged one.
  const multi = (whole.legs?.length ?? 0) > 1;
  const [legIndex, setLegIndex] = useState(0);
  const result = multi ? whole.legs[legIndex] : whole;
  const days = result.days;
  const [dayIndex, setDayIndex] = useState(() => Math.max(0, days.findIndex((d) => d.stops.length)));
  const [selectedId, setSelectedId] = useState(null);
  const [chatOpen, setChatOpen] = useState(false);
  const closeChat = useCallback(() => setChatOpen(false), []);

  // Opening the trip checks the forecast (the server only looks it up when the trip is within 16
  // days, and reuses a recent check). A failure here is silent: the plan is fine without it.
  useEffect(() => {
    if (!editable) return undefined;
    let live = true;
    checkWeather(tripId)
      .then((next) => live && setTrip(next))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [editable, tripId]);

  // Photos are looked up while the trip is planned and Wikimedia sometimes refuses; opening the
  // trip makes the server try the missing ones again, so ask for them a few times before the
  // icon stands in for good.
  const needsPhotos = Boolean(tripId) && !readOnly && lacksPhotos(whole);
  useEffect(() => {
    if (!needsPhotos) return undefined;
    let tries = 0;
    let live = true;
    const timer = setInterval(async () => {
      tries += 1;
      try {
        const fresh = await getTrip(tripId);
        if (live) setTrip((current) => ({ ...current, result: withNewPhotos(current.result, fresh.result) }));
      } catch {
        /* the icons stay; nothing to tell the visitor */
      }
      if (tries >= PHOTO_RETRIES) clearInterval(timer);
    }, PHOTO_RETRY_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [needsPhotos, tripId]);

  useEffect(() => {
    const previous = document.title;
    document.title = `${whole.city ?? request.destination ?? "Trip"} · Waypoint`;
    return () => {
      document.title = previous;
    };
  }, [whole.city, request.destination]);

  const placesById = useMemo(() => index(result.places, "id"), [result.places]);
  const entriesById = useMemo(() => index(result.shortlist, "place_id"), [result.shortlist]);
  const scheduledEntries = useMemo(() => {
    const ids = new Set(days.flatMap((d) => d.stops.map((s) => s.place_id)));
    return Object.fromEntries(Object.entries(entriesById).filter(([pid]) => ids.has(pid)));
  }, [days, entriesById]);

  const day = days[dayIndex];
  const dayNumber = (d) => daysBetween(request.start_date, d.date);
  const hasStops = days.some((d) => d.stops.length > 0);
  const errors = whole.checks.items.filter((i) => i.severity === "error");
  const transferIn = multi && legIndex > 0 && dayIndex === 0 ? whole.transfers[legIndex - 1] : null;
  const transferOut =
    multi && legIndex < whole.legs.length - 1 && dayIndex === days.length - 1
      ? whole.transfers[legIndex]
      : null;
  const scheduledAll = useMemo(() => {
    const ids = new Set(whole.days.flatMap((d) => d.stops.map((s) => s.place_id)));
    return Object.fromEntries(whole.shortlist.filter((e) => ids.has(e.place_id)).map((e) => [e.place_id, e]));
  }, [whole.days, whole.shortlist]);
  const chooseLeg = (i) => {
    setLegIndex(i);
    setDayIndex(Math.max(0, whole.legs[i].days.findIndex((d) => d.stops.length)));
    setSelectedId(null);
  };
  const tripDays = new Set(whole.days.map((d) => d.date)).size;

  const mapStops = (day?.stops ?? [])
    .map((s, i) => ({ number: i + 1, id: s.place_id, ...placesById[s.place_id] }))
    .filter((s) => s.lat != null)
    .map((s) => ({ id: s.id, number: s.number, name: s.name, lat: s.lat, lon: s.lon }));
  const hotel = result.stay && { name: result.stay.hotel.name, lat: result.stay.lat, lon: result.stay.lon };

  const select = (pid) => {
    setSelectedId(pid);
    document.getElementById(`stop-${pid}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const leftReason = {
    closed_all_days: "closed on every day of your trip",
    removed_by_user: "removed by you",
  };
  const left = result.dropped.map((d) => ({
    name: entriesById[d.place_id]?.name ?? placesById[d.place_id]?.name ?? d.place_id,
    reason: leftReason[d.reason] ?? "did not fit in the schedule",
    mustDo: d.must_do,
  }));

  const move = (pid, number, position) =>
    edits.run([{ op: "move", place_id: pid, day: number, ...(position ? { position } : {}) }]);
  const edit = editable && day && {
    pins: trip.pins ?? {},
    currentDay: dayNumber(day),
    dayOptions: days.map((d) => ({ number: dayNumber(d), label: `Day ${dayNumber(d)} · ${formatDay(d.date)}` })),
    disabled: edits.checking,
    onMove: (pid, number) => number !== dayNumber(day) && move(pid, number),
    onPin: (pid, time) => edits.run([{ op: "pin", place_id: pid, time }]),
    onRemove: (pid) => edits.run([{ op: "remove", place_id: pid }]),
  };
  const onDragEnd = ({ active, over }) => {
    if (!edit || !over || active.id === over.id) return;
    const target = String(over.id);
    if (target.startsWith("day:")) {
      const number = Number(target.slice(4));
      if (number !== edit.currentDay) move(active.id, number);
      return;
    }
    const position = day.stops.findIndex((s) => s.place_id === target) + 1;
    if (position > 0) move(active.id, edit.currentDay, position);
  };

  return (
    <DndContext sensors={sensors} collisionDetection={collide} onDragEnd={onDragEnd}>
    <Page wide>
      {!readOnly && !trip.can_edit && (
        <ViewerNotice />
      )}
      {readOnly && (
        <div
          role="status"
          className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-sky-200 bg-sky-50 px-4 py-2 text-sm text-sky-900"
        >
          <span>{banner ?? "This is a shared itinerary. You can look around but not change it."}</span>
          <Link to="/" className="font-medium underline">
            Plan your own trip
          </Link>
        </div>
      )}

      <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="break-words text-2xl font-semibold tracking-tight text-slate-900 sm:text-3xl">
            {whole.city ?? request.destination ?? "Your trip"}
          </h1>
          <p className="mt-1 text-slate-600">
            {formatDay(request.start_date, { month: "short", day: "numeric" })} –{" "}
            {formatDay(request.end_date, { month: "short", day: "numeric", year: "numeric" })} ·{" "}
            {tripDays} day{tripDays === 1 ? "" : "s"} · {request.travellers} traveller
            {request.travellers === 1 ? "" : "s"}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            {request.pace && <Badge tone="slate">{request.pace} pace</Badge>}
            <Badge tone="sky">costs are estimates</Badge>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {pdfPath && (
            <SecondaryAnchor href={apiUrl(pdfPath)} download>
              Download PDF
            </SecondaryAnchor>
          )}
          {!readOnly && (
            <PrimaryButton onClick={() => setChatOpen(true)}>Ask about this trip</PrimaryButton>
          )}
          {mayEdit && trip.can_share && <ShareControls tripId={tripId} initialShareId={trip.share_id} />}
          {editable && trip.version_count > 0 && (
            <SecondaryButton onClick={edits.undo} disabled={edits.checking}>
              Undo last change
            </SecondaryButton>
          )}
          <SecondaryButton onClick={() => window.print()} className="max-sm:hidden">
            Print
          </SecondaryButton>
        </div>
      </div>

      {editable && (
        <>
          <WeatherBanner
            weather={trip.weather}
            edits={edits}
            onAccept={async (operations) => {
              const outcome = await edits.run(operations);
              if (outcome.ok) setTrip(await checkWeather(tripId, true).catch(() => outcome.trip));
            }}
            onDismiss={async () => setTrip(await dismissWeather(tripId))}
          />
          <EditStatus edits={edits} />
          {edits.phase === "idle" && hasStops && (
            <p className="mb-4 text-sm text-slate-600">
              Drag a stop onto another day, or use Edit on a card to move, pin a start time or remove
              it. Every change is re-checked against opening hours and travel times.
            </p>
          )}
        </>
      )}

      {trip.status === "needs_user_input" && (
        <ErrorState
          className="mb-6 text-left"
          title="This plan needs attention"
          message={
            errors.length
              ? errors.map((e) => e.message).join(" ")
              : "Some of the requests could not be met."
          }
          action={!readOnly && <SecondaryLink to="/">Change my trip</SecondaryLink>}
        />
      )}

      {whole.unmatched_must_dos.length > 0 && (
        <div role="status" className="mb-6 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          We could not find: {whole.unmatched_must_dos.join(", ")}. They are not in the plan.
        </div>
      )}

      {multi && (
        <div role="tablist" aria-label="Cities" className="mb-3 flex gap-2 overflow-x-auto pb-1">
          {whole.legs.map((leg, i) => (
            <button
              key={leg.city}
              role="tab"
              aria-selected={i === legIndex}
              onClick={() => chooseLeg(i)}
              className={`whitespace-nowrap rounded-full border px-4 py-1.5 text-sm font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 ${
                i === legIndex
                  ? "border-indigo-600 bg-indigo-600 text-white"
                  : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              {leg.city.split(",")[0]}
            </button>
          ))}
        </div>
      )}

      {!hasStops && !transferIn && !transferOut ? (
        <EmptyState
          title="No stops could be scheduled"
          message="Nothing fit within the dates and pace. Try more days, a different pace or other interests."
          action={!readOnly && <SecondaryLink to="/">Change my trip</SecondaryLink>}
        />
      ) : (
        <>
          <div role="tablist" aria-label="Days" className="mb-4 flex gap-2 overflow-x-auto pb-1">
            {days.map((d, i) => (
              <DayTab
                key={d.date}
                number={dayNumber(d)}
                disabled={!edit}
                active={i === dayIndex}
                onClick={() => {
                  setDayIndex(i);
                  setSelectedId(null);
                }}
              >
                <div className="font-medium">Day {dayNumber(d)}</div>
                <div className={`whitespace-nowrap text-xs ${i === dayIndex ? "text-sky-100" : "text-slate-500"}`}>
                  {formatDay(d.date)}
                </div>
                <div className={`whitespace-nowrap text-xs ${i === dayIndex ? "text-sky-100" : "text-slate-500"}`}>
                  {d.stops.length} stop{d.stops.length === 1 ? "" : "s"}
                </div>
              </DayTab>
            ))}
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            {/* On a phone the map comes first: it is the answer to "where is all this?". */}
            <div className="order-first min-w-0 lg:order-last lg:sticky lg:top-4 lg:self-start">
              <TripMap hotel={hotel} stops={mapStops} route={day.route} selectedId={selectedId} onSelect={select} />
              {day.route && (
                <p className="mt-2 text-xs text-slate-500">
                  Road route for the day: {(day.route.distance_m / 1000).toFixed(1)} km, about{" "}
                  {Math.round(day.route.duration_min)} min of driving.
                </p>
              )}
            </div>

            <div role="tabpanel" className="min-w-0">
              {transferIn && <TransferCard transfer={transferIn} />}
              {day.stops.length === 0 ? (
                <EmptyState
                  title={transferIn || transferOut ? "No sightseeing on this travel day" : "A free day"}
                  message={explainEmptyDay({ transferIn, transferOut, anyLeftOut: left.length > 0 }).join(" ")}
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
                  edit={edit || undefined}
                />
              )}
              {transferOut && <TransferCard transfer={transferOut} />}
            </div>
          </div>
        </>
      )}

      {left.length > 0 && (
        <section className="mt-6 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700">
          <h2 className="font-medium text-slate-900">Left out</h2>
          <ul className="mt-1 list-disc break-words pl-5">
            {left.map((l) => (
              <li key={l.name}>
                {l.name}
                {l.mustDo && " (a must-do)"}: {l.reason}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="mt-8 grid items-start gap-6 md:grid-cols-2 xl:grid-cols-3">
        <ChecksPanel checks={whole.checks} request={request} />
        <StayCard stay={result.stay} />
        <ClimateCard climate={result.climate} />
        <CostCard result={whole} request={request} stopsById={multi ? scheduledAll : scheduledEntries} />
        <LocalNotes brief={result.brief} />
      </div>

      <Sources sources={whole.sources} />

      <div className="mt-6">
        <Link to="/" className="text-sm text-sky-700 hover:underline">
          {readOnly ? "Plan your own trip" : "Plan another trip"}
        </Link>
      </div>
      {chatOpen && !readOnly && <ChatPanel tripId={tripId} onClose={closeChat} onApply={editable ? edits.run : null} />}
    </Page>
    </DndContext>
  );
}
