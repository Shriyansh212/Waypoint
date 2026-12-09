import { Badge, EstimateTag } from "../ui";
import { formatEstimate, formatMinutes, formatTime } from "../../lib/format";
import { StopPhoto } from "./PhotoCredit";

function TravelRow({ minutes, fromHotel }) {
  return (
    <li className="flex items-center gap-2 py-1.5 pl-5 text-xs text-slate-500">
      <span className="h-6 border-l-2 border-dashed border-slate-300" />
      {formatMinutes(minutes)} by car {fromHotel ? "from your stay" : "from the previous stop"}
    </li>
  );
}

function LunchRow({ lunch }) {
  return (
    <li className="rounded-xl border border-dashed border-amber-300 bg-amber-50 px-4 py-2 text-sm text-amber-900">
      Lunch break · {formatTime(lunch.start)} – {formatTime(lunch.end)}
    </li>
  );
}

function StopCard({ stop, number, info, entry, photo, tip, selected, onSelect, hoursNote }) {
  const waits = stop.start !== stop.arrive;
  const name = info?.name ?? entry?.name;
  return (
    <li
      id={`stop-${stop.place_id}`}
      onClick={() => onSelect(stop.place_id)}
      className={`cursor-pointer overflow-hidden rounded-xl border bg-white shadow-sm transition ${
        selected ? "border-amber-400 ring-2 ring-amber-200" : "border-slate-200"
      }`}
    >
      <StopPhoto photo={photo} name={name} />
      <div className="p-4">
        <div className="flex items-start gap-3">
          <span className="grid size-7 shrink-0 place-items-center rounded-full bg-sky-600 text-sm font-bold text-white">
            {number}
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="break-words text-base font-semibold text-slate-900">
              {/* A real button so the card can be selected from the keyboard. The whole card also
                  reacts to clicks, and the photo credit stays a normal link (not inside a button). */}
              <button
                type="button"
                aria-pressed={selected}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelect(stop.place_id);
                }}
                className="text-left focus:outline-none focus-visible:underline"
              >
                {name}
              </button>
            </h3>
            <p className="text-sm text-slate-700">
              {formatTime(stop.start)} – {formatTime(stop.depart)}
              <span className="text-slate-500"> · {formatMinutes(entry?.duration_min ?? 0)}</span>
            </p>
            {waits && (
              <p className="text-xs text-slate-500">
                Arrive {formatTime(stop.arrive)}, visit starts {formatTime(stop.start)}
              </p>
            )}
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {entry && (
            <span className="text-sm text-slate-700">
              {formatEstimate(entry.est_cost)} <EstimateTag />
            </span>
          )}
          {hoursNote && <Badge tone="amber">{hoursNote}</Badge>}
        </div>
        {tip && (
          <p className="mt-3 break-words rounded-lg bg-slate-50 p-3 text-sm text-slate-700">{tip}</p>
        )}
      </div>
    </li>
  );
}

/** One day: the writer's intro, then cards joined by travel rows, with lunch where it falls. */
export default function DayTimeline({ day, intro, placesById, entriesById, tips, selectedId, onSelect }) {
  const items = [];
  let lunchPlaced = !day.lunch;
  day.stops.forEach((stop, i) => {
    if (!lunchPlaced && stop.start >= day.lunch.start) {
      items.push(<LunchRow key="lunch" lunch={day.lunch} />);
      lunchPlaced = true;
    }
    items.push(<TravelRow key={`t${i}`} minutes={stop.travel_min_from_previous} fromHotel={i === 0} />);
    const info = placesById[stop.place_id];
    items.push(
      <StopCard
        key={stop.place_id}
        stop={stop}
        number={i + 1}
        info={info}
        entry={entriesById[stop.place_id]}
        photo={info?.photo}
        tip={tips[stop.place_id]}
        selected={selectedId === stop.place_id}
        onSelect={onSelect}
        hoursNote={
          info && info.hours_confidence !== "verified"
            ? info.hours_confidence === "open_access_assumed"
              ? "Open-access place, hours assumed"
              : "Opening hours unverified"
            : null
        }
      />,
    );
  });
  if (!lunchPlaced) items.push(<LunchRow key="lunch" lunch={day.lunch} />);

  return (
    <div>
      {intro && <p className="mb-4 break-words text-slate-700">{intro}</p>}
      <ol className="space-y-0">{items}</ol>
      {day.stops.length > 0 && (
        <p className="mt-2 pl-5 text-xs text-slate-500">
          Back at your stay around {formatTime(day.hotel_return)} · {formatMinutes(day.travel_min)}{" "}
          of driving in total
        </p>
      )}
    </div>
  );
}
