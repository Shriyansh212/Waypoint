import { Card, EstimateTag } from "../ui";
import { formatEstimate, formatRupees, usdToInr } from "../../lib/currency";
import { safeUrl } from "../../lib/safe";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

// What the validator checks, in plain words. `when` hides rules that do not apply to this trip.
const RULES = [
  { code: "CLOSED", label: "Every stop is open when you arrive" },
  { code: "TRANSFER", label: "There is enough time to get between stops" },
  { code: "DAY_TOO_LONG", label: "No day runs longer than your pace allows" },
  {
    code: "TRANSFER_DAY",
    label: "Nothing is planned while you travel between cities",
    when: (r, found) => r.legs?.length > 1 || found,
  },
  { code: "BUDGET", label: "Estimated costs are within your budget", when: (r) => r.budget },
  { code: "MUST_DO_MISSING", label: "Your must-dos are all included", when: (r) => r.must_do?.length },
  { code: "UNKNOWN_PLACE", label: "Every stop is a known place", when: (r, found) => found },
];

export function ChecksPanel({ checks, request }) {
  const byCode = {};
  for (const item of checks.items) (byCode[item.code] ??= []).push(item);
  const unverified = byCode.UNVERIFIED_HOURS ?? [];
  const failedRules = RULES.filter((r) => byCode[r.code]?.some((i) => i.severity === "error"));

  return (
    <Card
      title="Constraints checked"
      aside={
        <span className="text-sm text-slate-600">
          {checks.passed} of {checks.total} passed
        </span>
      }
    >
      {checks.total === 0 ? (
        <p className="text-sm text-slate-600">No checks were run because no plan was built.</p>
      ) : (
        <ul className="space-y-2">
          {RULES.filter((r) => !r.when || r.when(request, Boolean(byCode[r.code]))).map((rule) => {
            const failures = (byCode[rule.code] ?? []).filter((i) => i.severity === "error");
            return (
              <li key={rule.code} className="flex gap-2 text-sm">
                <span
                  aria-hidden="true"
                  className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-full text-xs font-bold text-white ${
                    failures.length ? "bg-red-500" : "bg-emerald-500"
                  }`}
                >
                  {failures.length ? "×" : "✓"}
                </span>
                <div>
                  <span className="text-slate-800">
                    <span className="sr-only">{failures.length ? "Failed: " : "Passed: "}</span>
                    {rule.label}
                  </span>
                  {failures.map((f, i) => (
                    <p key={i} className="text-red-700">
                      {f.message}
                    </p>
                  ))}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {unverified.length > 0 && (
        <details open={unverified.length <= 3} className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-3">
          <summary className="cursor-pointer text-sm font-medium text-amber-900">
            Opening hours we could not verify ({unverified.length})
          </summary>
          <p className="mt-1 text-xs text-amber-900">
            These places have no confirmed hours. Check before you go.
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-amber-900">
            {unverified.map((w, i) => (
              <li key={i}>{w.message}</li>
            ))}
          </ul>
        </details>
      )}
      {failedRules.length > 0 && (
        <p className="mt-3 text-xs text-slate-500">
          Rules marked × could not be met. The plan keeps what fits and leaves the rest out.
        </p>
      )}
    </Card>
  );
}

export function StayCard({ stay }) {
  if (!stay) return null;
  return (
    <Card title="Where to stay">
      <p className="text-base font-medium text-slate-900">{stay.hotel.name}</p>
      <p className="mt-1 text-sm text-slate-600">
        {stay.source === "lodging"
          ? "Chosen close to the middle of your plan, so each day starts and ends nearby."
          : "No lodging data was found here, so every day starts from the middle of your plan. Use the links to search for a place to stay."}
      </p>
      <ul className="mt-3 flex flex-wrap gap-2">
        {stay.links.map((link) => {
          const url = safeUrl(link.url);
          return (
            url && (
              <li key={link.site}>
                <a
                  href={url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-block rounded-lg border border-sky-200 bg-sky-50 px-3 py-1.5 text-sm font-medium text-sky-800 hover:bg-sky-100"
                >
                  Search on {link.site}
                </a>
              </li>
            )
          );
        })}
      </ul>
      <p className="mt-2 text-xs text-slate-500">
        These links open a search for your dates. We do not know prices or availability.
      </p>
      {stay.alternatives.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer text-slate-700">Other nearby options</summary>
          <ul className="mt-2 space-y-1 text-slate-600">
            {stay.alternatives.map((a) => (
              <li key={a.place_id}>
                {a.name}{" "}
                <span className="text-xs text-slate-500">
                  ({(a.distance_to_centre_m / 1000).toFixed(1)} km from the centre of your plan)
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}

export function ClimateCard({ climate }) {
  if (!climate) return null;
  const best = climate.best_months.map((m) => MONTHS[m - 1]);
  return (
    <Card title={`Weather in ${MONTHS[climate.month - 1]}`}>
      <dl className="grid grid-cols-3 gap-3 text-center">
        <div>
          <dt className="text-xs text-slate-500">Typical high</dt>
          <dd className="text-lg font-semibold text-slate-900">{Math.round(climate.avg_max_c)}°C</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Typical low</dt>
          <dd className="text-lg font-semibold text-slate-900">{Math.round(climate.avg_min_c)}°C</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Rainy days</dt>
          <dd className="text-lg font-semibold text-slate-900">{Math.round(climate.rainy_days)}</dd>
        </div>
      </dl>
      {best.length > 0 && (
        <p className="mt-3 text-sm text-slate-600">Usually the most comfortable months: {best.join(", ")}.</p>
      )}
      <p className="mt-2 text-xs text-slate-500">
        Averages for the month over {climate.years[0]}–{climate.years[1]}, not a forecast.
      </p>
    </Card>
  );
}

export function CostCard({ result, request, stopsById }) {
  const scheduled = Object.values(stopsById);
  const total = result.estimated_cost_usd;
  const over = request.budget != null && total > request.budget;
  return (
    <Card title="Cost estimate" aside={<EstimateTag />}>
      <p className="text-2xl font-semibold text-slate-900">{formatEstimate(total)}</p>
      <p className="text-sm text-slate-600">
        for {request.travellers} traveller{request.travellers === 1 ? "" : "s"}, entries and food at the stops
        only
      </p>
      {request.budget != null && (
        <p className={`mt-1 text-sm ${over ? "text-red-700" : "text-emerald-700"}`}>
          {over ? "Over" : "Within"} your budget of {formatRupees(usdToInr(request.budget))}
        </p>
      )}
      <ul className="mt-3 divide-y divide-slate-100 text-sm">
        {scheduled.map((e) => (
          <li key={e.place_id} className="flex justify-between gap-3 py-1.5">
            <span className="text-slate-700">{e.name}</span>
            <span className="shrink-0 text-slate-600">
              {formatEstimate(e.est_cost)}
              {e.cost_source === "category_default" && (
                <span title="A typical price for this kind of place, not for this one"> *</span>
              )}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-slate-500">
        These are estimates, not quoted prices. * = a typical price for this kind of place. Travel, hotels and
        tickets bought elsewhere are not included.
      </p>
    </Card>
  );
}

/** A long summary as short paragraphs of two sentences each, so it can be read, not just scanned. */
export function summaryParagraphs(summary, perParagraph = 2) {
  const sentences = summary.trim().split(/(?<=[.!?])\s+(?=[A-Z"'(])/);
  const paragraphs = [];
  for (let i = 0; i < sentences.length; i += perParagraph) {
    paragraphs.push(sentences.slice(i, i + perParagraph).join(" "));
  }
  return paragraphs;
}

export function LocalNotes({ brief }) {
  if (!brief || !brief.summary) return null;
  return (
    <Card title="Local notes">
      <div className="space-y-3 text-sm leading-relaxed text-slate-700">
        {summaryParagraphs(brief.summary).map((p, i) => (
          <p key={i}>{p}</p>
        ))}
      </div>
      {brief.highlights.length > 0 && (
        <>
          <h3 className="mt-5 text-xs font-semibold uppercase tracking-wide text-slate-500">Highlights</h3>
          <ul className="mt-2 divide-y divide-slate-100">
            {brief.highlights.map((h, i) => (
              <li key={i} className="py-3 first:pt-1 last:pb-1">
                <p className="text-sm leading-relaxed text-slate-800">{h.text}</p>
                {safeUrl(h.source.url) && (
                  <a
                    href={safeUrl(h.source.url)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="mt-1.5 inline-block rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-200"
                  >
                    {h.source.title}
                  </a>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="mt-4 border-t border-slate-100 pt-3 text-xs text-slate-500">
        From Wikivoyage, licensed CC BY-SA 4.0.
      </p>
    </Card>
  );
}

export function Sources({ sources }) {
  const seen = new Set();
  const unique = sources.filter((s) => (seen.has(s.url) ? false : seen.add(s.url)));
  return (
    <footer className="mt-10 border-t border-slate-200 pt-4 text-xs text-slate-500">
      <h2 className="font-medium text-slate-600">Sources</h2>
      <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
        {unique.map((s) => (
          <li key={s.url}>
            {safeUrl(s.url) ? (
              <a href={safeUrl(s.url)} target="_blank" rel="noopener noreferrer" className="underline">
                {s.name}
              </a>
            ) : (
              s.name
            )}
            {s.license && ` (${s.license})`}
          </li>
        ))}
      </ul>
    </footer>
  );
}
