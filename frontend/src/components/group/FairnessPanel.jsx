import { Card } from "../ui";

function Bar({ label, pct }) {
  if (pct === null) {
    return (
      <p className="text-xs text-slate-500">
        {label}: <span className="text-slate-400">nothing asked for</span>
      </p>
    );
  }
  return (
    <div>
      <div className="flex justify-between text-xs text-slate-600">
        <span>{label}</span>
        <span>{pct}%</span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="mt-1 h-2 overflow-hidden rounded-full bg-slate-100"
      >
        <div
          className={`h-full rounded-full ${pct >= 60 ? "bg-emerald-500" : pct >= 30 ? "bg-amber-500" : "bg-rose-500"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

/** For each member: how much of what they asked for the plan covers. */
export default function FairnessPanel({ rows }) {
  if (!rows?.length) return null;
  return (
    <Card title="Is the plan fair?">
      <p className="mb-3 text-sm text-slate-600">
        For each person, the share of their interests (by importance) and of their must-dos that
        the plan includes.
      </p>
      <ul className="grid gap-3 sm:grid-cols-2" aria-label="Fairness by member">
        {rows.map((row) => (
          <li key={row.member_id} className="rounded-lg border border-slate-200 p-3">
            <p className="font-medium text-slate-900">{row.name}</p>
            <div className="mt-2 space-y-2">
              <Bar label="Interests covered" pct={row.interest_pct} />
              <Bar label="Must-dos covered" pct={row.must_do_pct} />
            </div>
            <p className="mt-2 text-xs text-slate-500">
              {row.stops_serving} {row.stops_serving === 1 ? "stop was" : "stops were"} chosen for
              them
            </p>
            {row.must_dos.some((m) => !m.covered) && (
              <p className="mt-1 text-xs text-amber-700">
                Missing: {row.must_dos.filter((m) => !m.covered).map((m) => m.name).join(", ")}
              </p>
            )}
            {row.interests.some((i) => i.stops === 0) && (
              <p className="mt-1 text-xs text-slate-500">
                No stop yet for: {row.interests.filter((i) => i.stops === 0).map((i) => i.interest).join(", ")}
              </p>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
