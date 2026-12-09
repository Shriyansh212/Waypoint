import { formatMinutes, formatTime } from "../../lib/format";
import { safeUrl } from "../../lib/safe";
import { Badge } from "../ui";

const MODE = { road: "By road", rail: "By train", flight: "By air" };
const city = (name) => name.split(",")[0];

/**
 * A travel day between two cities. Only the road time is measured; train and flight times are
 * estimates from the distance, always labelled, with search links to check the real thing.
 */
export default function TransferCard({ transfer }) {
  return (
    <section
      aria-label={`Travel from ${city(transfer.from_city)} to ${city(transfer.to_city)}`}
      className="my-4 rounded-xl border border-indigo-200 bg-indigo-50 p-4"
    >
      <h3 className="font-medium text-indigo-950">
        Travel day: {city(transfer.from_city)} → {city(transfer.to_city)}
      </h3>
      <p className="mt-1 text-sm text-indigo-900">
        Leave about {formatTime(transfer.depart)}, arrive about {formatTime(transfer.arrive)}. The
        rest of the day is planned around the journey.
      </p>
      <ul className="mt-3 space-y-3">
        {transfer.options.map((o) => (
          <li key={o.mode} className="rounded-lg bg-white p-3 text-sm shadow-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-slate-900">{MODE[o.mode] ?? o.mode}</span>
              <span className="text-slate-700">
                about {formatMinutes(o.minutes)} · {Math.round(o.distance_km)} km
              </span>
              {o.estimated ? <Badge tone="sky">estimate</Badge> : <Badge tone="slate">measured</Badge>}
              {o.mode === transfer.chosen_mode && <Badge tone="slate">used for the schedule</Badge>}
            </div>
            <p className="mt-1 text-xs text-slate-600">{o.basis}</p>
            {o.links.length > 0 && (
              <p className="mt-1 flex flex-wrap gap-x-3 text-xs">
                {o.links.map(
                  (l) =>
                    safeUrl(l.url) && (
                      <a
                        key={l.url}
                        href={safeUrl(l.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-sky-700 underline"
                      >
                        {l.label}
                      </a>
                    ),
                )}
              </p>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
