import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getDemoIndex } from "../api";
import { StopPhoto } from "./itinerary/PhotoCredit";
import { EstimateTag } from "./ui";

/**
 * Three finished example trips, read from static files on the frontend host. They show up even
 * while the backend is asleep. If the files cannot be loaded the section simply is not shown.
 */
export default function DemoTrips() {
  const [cards, setCards] = useState([]);

  useEffect(() => {
    const controller = new AbortController();
    getDemoIndex(controller.signal)
      .then(setCards)
      .catch(() => {});
    return () => controller.abort();
  }, []);

  if (cards.length === 0) return null;
  return (
    <section aria-labelledby="demo-heading" className="mt-8">
      <h2 id="demo-heading" className="text-lg font-semibold text-slate-900">
        See a finished trip
      </h2>
      <p className="mt-1 text-sm text-slate-600">
        Planned by Waypoint and checked against opening hours and travel times. Open one instantly.
      </p>
      <ul className="mt-4 grid gap-4 sm:grid-cols-3">
        {cards.map((c) => (
          <li key={c.slug} className="min-w-0">
            <Link
              to={`/demo/${c.slug}`}
              className="block h-full overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm transition hover:border-sky-300 hover:shadow"
            >
              {c.cover ? (
                <StopPhoto photo={c.cover} name={c.destination} />
              ) : (
                <div className="h-24 bg-gradient-to-br from-sky-100 to-slate-100" />
              )}
              <div className="p-3">
                <p className="break-words font-medium text-slate-900">{c.title}</p>
                <p className="mt-1 text-xs text-slate-600">
                  {c.stops} stops · about ${Math.round(c.estimated_cost_usd)} <EstimateTag />
                </p>
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
