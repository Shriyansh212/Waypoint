import { useState } from "react";
import { searchCities } from "../api";
import Autocomplete from "./Autocomplete";

export const MAX_LEGS = 5;
export const MAX_NIGHTS = 10;

let nextKey = 1;
export const newLeg = (city = null) => ({ key: nextKey++, city, nights: "2" });

const grip = (
  <svg viewBox="0 0 20 20" className="size-5" fill="currentColor" aria-hidden="true">
    <circle cx="7" cy="5" r="1.5" />
    <circle cx="13" cy="5" r="1.5" />
    <circle cx="7" cy="10" r="1.5" />
    <circle cx="13" cy="10" r="1.5" />
    <circle cx="7" cy="15" r="1.5" />
    <circle cx="13" cy="15" r="1.5" />
  </svg>
);

const iconButton =
  "grid size-8 place-items-center rounded-md border border-slate-300 bg-white text-slate-600 hover:bg-slate-50 disabled:opacity-30 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500";

/**
 * The cities of a multi-city trip, in travel order. Reorder by dragging the handle or with the
 * arrow buttons (the buttons are the keyboard and touch way). Rows are keyed, so each row's
 * city search keeps its text when it moves.
 */
export default function CityList({ legs, onChange, errors = [] }) {
  const [dragging, setDragging] = useState(null);

  const move = (from, to) => {
    if (to < 0 || to >= legs.length || from === to) return;
    const next = [...legs];
    next.splice(to, 0, next.splice(from, 1)[0]);
    onChange(next);
  };
  const update = (i, patch) => onChange(legs.map((l, j) => (j === i ? { ...l, ...patch } : l)));

  return (
    <div>
      <ol aria-label="Cities in travel order" className="space-y-3">
        {legs.map((leg, i) => (
          <li
            key={leg.key}
            onDragOver={(e) => dragging !== null && e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              if (dragging !== null) move(dragging, i);
              setDragging(null);
            }}
            className={`rounded-lg border bg-white p-3 ${
              dragging === i ? "border-sky-400 opacity-60" : "border-slate-200"
            }`}
          >
            <div className="flex items-start gap-2">
              <span
                draggable
                role="img"
                aria-label={`Drag to reorder city ${i + 1}`}
                title="Drag to reorder"
                onDragStart={(e) => {
                  setDragging(i);
                  e.dataTransfer.effectAllowed = "move";
                  e.dataTransfer.setData("text/plain", String(i));
                  const row = e.currentTarget.closest("li");
                  if (row) e.dataTransfer.setDragImage(row, 16, 16);
                }}
                onDragEnd={() => setDragging(null)}
                className="mt-7 cursor-grab text-slate-400 active:cursor-grabbing max-sm:hidden"
              >
                {grip}
              </span>
              <div className="min-w-0 flex-1">
                <Autocomplete
                  label={`City ${i + 1}`}
                  placeholder="Start typing a city"
                  search={searchCities}
                  selected={leg.city}
                  onSelect={(city) => update(i, { city })}
                />
              </div>
              <div className="w-20 shrink-0">
                <label htmlFor={`nights-${leg.key}`} className="block text-sm font-medium text-slate-700">
                  Nights
                </label>
                <input
                  id={`nights-${leg.key}`}
                  type="number"
                  min="1"
                  max={MAX_NIGHTS}
                  inputMode="numeric"
                  value={leg.nights}
                  onChange={(e) => update(i, { nights: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-200"
                />
              </div>
            </div>
            {errors[i] && (
              <p role="alert" className="mt-1 text-sm text-red-700">
                {errors[i]}
              </p>
            )}
            <div className="mt-2 flex items-center justify-end gap-1.5">
              <button
                type="button"
                className={iconButton}
                disabled={i === 0}
                onClick={() => move(i, i - 1)}
                aria-label={`Move city ${i + 1} up`}
              >
                ↑
              </button>
              <button
                type="button"
                className={iconButton}
                disabled={i === legs.length - 1}
                onClick={() => move(i, i + 1)}
                aria-label={`Move city ${i + 1} down`}
              >
                ↓
              </button>
              <button
                type="button"
                className={iconButton}
                disabled={legs.length <= 2}
                onClick={() => onChange(legs.filter((_, j) => j !== i))}
                aria-label={`Remove city ${i + 1}`}
              >
                ×
              </button>
            </div>
          </li>
        ))}
      </ol>
      <button
        type="button"
        disabled={legs.length >= MAX_LEGS}
        onClick={() => onChange([...legs, newLeg()])}
        className="mt-3 rounded-lg border border-dashed border-slate-300 px-3 py-2 text-sm font-medium text-sky-700 hover:bg-sky-50 disabled:opacity-40"
      >
        + Add a city
      </button>
      {legs.length >= MAX_LEGS && (
        <span className="ml-2 text-xs text-slate-500">Up to {MAX_LEGS} cities.</span>
      )}
    </div>
  );
}
