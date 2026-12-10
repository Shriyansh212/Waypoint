import { useState } from "react";
import { SortableContext, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Badge, EstimateTag } from "../ui";
import { formatEstimate, formatMinutes, formatTime } from "../../lib/format";
import { StopPhoto } from "./PhotoCredit";
import { hoursFor, mapsSearchUrl } from "../../lib/hours";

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

const small =
  "rounded-md border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 disabled:cursor-not-allowed disabled:opacity-50";

/** Move, pin and remove controls for one stop: the keyboard and touch alternative to dragging. */
function StopEditor({ stop, name, pin, edit }) {
  const [time, setTime] = useState(pin ?? stop.start.slice(0, 5));
  const id = stop.place_id;
  return (
    <div
      className="mt-3 flex flex-wrap items-end gap-x-4 gap-y-2 rounded-lg bg-slate-50 p-3 text-sm"
      onClick={(e) => e.stopPropagation()}
    >
      <label className="flex flex-col gap-1 text-xs text-slate-600">
        Move to day
        <select
          aria-label={`Move ${name} to day`}
          value={edit.currentDay}
          disabled={edit.disabled}
          onChange={(e) => edit.onMove(id, Number(e.target.value))}
          className="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm"
        >
          {edit.dayOptions.map((d) => (
            <option key={d.number} value={d.number}>
              {d.label}
            </option>
          ))}
        </select>
      </label>
      <div className="flex items-end gap-2">
        <label className="flex flex-col gap-1 text-xs text-slate-600">
          Start at
          <input
            type="time"
            aria-label={`Pin ${name} to a start time`}
            value={time}
            onChange={(e) => setTime(e.target.value)}
            className="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm"
          />
        </label>
        <button
          type="button"
          className={small}
          disabled={edit.disabled || !time}
          onClick={() => edit.onPin(id, time)}
        >
          Pin time
        </button>
        {pin && (
          <button type="button" className={small} disabled={edit.disabled} onClick={() => edit.onPin(id, null)}>
            Unpin
          </button>
        )}
      </div>
      <button
        type="button"
        className={`${small} !border-red-200 !text-red-700 hover:!bg-red-50`}
        disabled={edit.disabled}
        onClick={() => edit.onRemove(id)}
      >
        Remove from plan
      </button>
    </div>
  );
}

function StopCard({ stop, number, date, info, entry, photo, tip, selected, onSelect, hoursNote, edit, drag }) {
  const [open, setOpen] = useState(false);
  const waits = stop.start !== stop.arrive;
  const name = info?.name ?? entry?.name;
  const pin = edit?.pins?.[stop.place_id];
  const hours = hoursFor(info, date);
  return (
    <li
      id={`stop-${stop.place_id}`}
      ref={drag?.setNodeRef}
      style={drag?.style}
      onClick={() => onSelect(stop.place_id)}
      className={`cursor-pointer overflow-hidden rounded-xl border bg-white shadow-sm transition ${
        selected ? "border-amber-400 ring-2 ring-amber-200" : "border-slate-200"
      } ${drag?.isDragging ? "relative z-10 opacity-80 shadow-lg" : ""}`}
    >
      <StopPhoto photo={photo} name={name} place={info} />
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
            {hours && (
              <p data-testid="opening-hours" className="mt-0.5 text-xs text-slate-600">
                {hours.kind === "open" && <>Open {hours.text}</>}
                {hours.kind === "closed" && <>{hours.text}</>}
                {hours.kind === "listed" && <>Hours as listed: {hours.text}</>}
                {hours.kind === "unknown" && (
                  <>
                    {hours.text} ·{" "}
                    <a
                      href={mapsSearchUrl(info)}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      className="font-medium text-sky-700 underline"
                    >
                      Check on Google Maps
                    </a>
                  </>
                )}
              </p>
            )}
          </div>
          {edit && (
            <div className="flex shrink-0 items-center gap-1" onClick={(e) => e.stopPropagation()}>
              <button
                type="button"
                className={small}
                aria-expanded={open}
                aria-label={`Edit ${name}`}
                onClick={() => setOpen((v) => !v)}
              >
                Edit
              </button>
              <button
                type="button"
                ref={drag?.setActivatorNodeRef}
                {...drag?.attributes}
                {...drag?.listeners}
                aria-label={`Drag ${name} to reorder or onto another day`}
                disabled={edit.disabled}
                style={{ touchAction: "none" }}
                className={`${small} cursor-grab active:cursor-grabbing`}
              >
                ⠿
              </button>
            </div>
          )}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {entry && (
            <span className="text-sm text-slate-700">
              {formatEstimate(entry.est_cost)} <EstimateTag />
            </span>
          )}
          {pin && <Badge tone="sky">Pinned to {formatTime(pin)}</Badge>}
          {hoursNote && <Badge tone="amber">{hoursNote}</Badge>}
        </div>
        {tip && (
          <p className="mt-3 break-words rounded-lg bg-slate-50 p-3 text-sm text-slate-700">{tip}</p>
        )}
        {edit && open && <StopEditor stop={stop} name={name} pin={pin} edit={edit} />}
      </div>
    </li>
  );
}

/** A card that can be dragged: the same card, wired to dnd-kit's sortable list. */
function SortableStopCard(props) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } =
    useSortable({ id: props.stop.place_id, disabled: props.edit.disabled });
  const drag = {
    setNodeRef,
    setActivatorNodeRef,
    attributes,
    listeners,
    isDragging,
    style: { transform: CSS.Translate.toString(transform), transition },
  };
  return <StopCard {...props} drag={drag} />;
}

/**
 * One day: the writer's intro, then cards joined by travel rows, with lunch where it falls.
 * With `edit` (the owner's view of an editable trip) the cards can be dragged to reorder and have
 * move / pin / remove controls; the drag itself is handled by the DndContext around this.
 */
export default function DayTimeline({ day, intro, placesById, entriesById, tips, selectedId, onSelect, edit }) {
  const items = [];
  let lunchPlaced = !day.lunch;
  const Card = edit ? SortableStopCard : StopCard;
  day.stops.forEach((stop, i) => {
    if (!lunchPlaced && stop.start >= day.lunch.start) {
      items.push(<LunchRow key="lunch" lunch={day.lunch} />);
      lunchPlaced = true;
    }
    items.push(<TravelRow key={`t${i}`} minutes={stop.travel_min_from_previous} fromHotel={i === 0} />);
    const info = placesById[stop.place_id];
    items.push(
      <Card
        key={stop.place_id}
        stop={stop}
        number={i + 1}
        date={day.date}
        info={info}
        entry={entriesById[stop.place_id]}
        photo={info?.photo}
        tip={tips[stop.place_id]}
        selected={selectedId === stop.place_id}
        onSelect={onSelect}
        edit={edit}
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

  const list = <ol key={day.date} className="stagger space-y-0">{items}</ol>;
  return (
    <div aria-busy={edit?.disabled || undefined}>
      {intro && <p className="mb-4 break-words text-slate-700">{intro}</p>}
      {edit ? (
        <SortableContext items={day.stops.map((s) => s.place_id)} strategy={verticalListSortingStrategy}>
          {list}
        </SortableContext>
      ) : (
        list
      )}
      {day.stops.length > 0 && (
        <p className="mt-2 pl-5 text-xs text-slate-500">
          Back at your stay around {formatTime(day.hotel_return)} · {formatMinutes(day.travel_min)}{" "}
          of driving in total
        </p>
      )}
    </div>
  );
}
