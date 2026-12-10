import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getDemoIndex } from "../api";
import { StopPhoto } from "./itinerary/PhotoCredit";
import { formatEstimate } from "../lib/currency";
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
    <section aria-labelledby="demo-heading" className="mt-12">
      <h2 id="demo-heading" className="text-xl font-semibold text-slate-900">
        See a finished trip
      </h2>
      <p className="mt-1 text-sm text-slate-600">
        Planned by Waypoint and checked against opening hours and travel times. Open one instantly.
      </p>
      <ul className="mt-4 grid gap-4 sm:grid-cols-3">
        {cards.map((c) => (
          <li key={c.slug} className="min-w-0">
            {/* The title link is stretched over the whole card; the photo credit's own links
                sit above it, so no link is nested inside another. */}
            <div className="relative h-full overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition duration-200 focus-within:border-sky-400 hover:-translate-y-1 hover:border-sky-400 hover:shadow-lg">
              <div className="relative z-10">
                {c.cover ? (
                  <StopPhoto photo={c.cover} name={c.destination} compact />
                ) : (
                  <div className="h-44 bg-gradient-to-br from-sky-100 via-amber-50 to-slate-100 sm:h-36" />
                )}
              </div>
              <div className="p-4">
                <Link
                  to={`/demo/${c.slug}`}
                  className="break-words text-base font-semibold text-slate-900 after:absolute after:inset-0"
                >
                  {c.title}
                </Link>
                <p className="mt-1 text-xs text-slate-600">
                  {c.stops} stops · about {formatEstimate(c.estimated_cost_usd).replace("~", "")} <EstimateTag />
                </p>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
