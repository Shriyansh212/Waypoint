import { useState } from "react";
import { inrToUsd, usdToInr } from "../../lib/currency";
import { INTERESTS } from "../../lib/interests";
import { Card, PrimaryButton } from "../ui";

const WEIGHTS = [
  [0, "Not for me"],
  [1, "1 · a little"],
  [2, "2"],
  [3, "3 · like it"],
  [4, "4"],
  [5, "5 · a lot"],
];
const MAX_LIST = 10;

const lines = (text) =>
  [...new Set(text.split(/[\n,]/).map((t) => t.trim()).filter(Boolean))].slice(0, MAX_LIST);
const money = (text) => (text.trim() === "" ? null : Number(text));

/**
 * One member's wishes: a budget range, how much each interest matters (0 to 5), places they
 * must see and things they refuse. The group's plan merges everyone's.
 */
export default function ProfileForm({ initial, onSave, saved }) {
  // The API counts in dollars; the form is in rupees.
  const [min, setMin] = useState(initial?.budget_min == null ? "" : Math.round(usdToInr(initial.budget_min)));
  const [max, setMax] = useState(initial?.budget_max == null ? "" : Math.round(usdToInr(initial.budget_max)));
  const [weights, setWeights] = useState(initial?.interests ?? {});
  const [mustDos, setMustDos] = useState((initial?.must_dos ?? []).join("\n"));
  const [dealbreakers, setDealbreakers] = useState((initial?.dealbreakers ?? []).join(", "));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async (event) => {
    event.preventDefault();
    const lo = money(String(min));
    const hi = money(String(max));
    if ((lo !== null && !(lo >= 0)) || (hi !== null && !(hi > 0))) {
      return setError("Enter the budget as amounts in rupees (₹), per person.");
    }
    if (lo !== null && hi !== null && lo > hi) {
      return setError("The lowest budget is above the highest.");
    }
    setError(null);
    setBusy(true);
    const result = await onSave({
      budget_min: lo === null ? null : inrToUsd(lo),
      budget_max: hi === null ? null : inrToUsd(hi),
      interests: Object.fromEntries(Object.entries(weights).filter(([, w]) => w > 0)),
      must_dos: lines(mustDos),
      dealbreakers: lines(dealbreakers),
    });
    setBusy(false);
    if (result) setError(result);
  };

  return (
    <Card title={saved ? "Your preferences (saved)" : "Your preferences"}>
      <form onSubmit={submit} className="space-y-5" aria-label="Your preferences">
        <fieldset>
          <legend className="text-sm font-medium text-slate-800">Budget per person (₹)</legend>
          <div className="mt-2 flex gap-3">
            <label className="text-sm text-slate-600">
              Lowest
              <input
                type="number"
                min="0"
                inputMode="decimal"
                value={min}
                onChange={(e) => setMin(e.target.value)}
                className="mt-1 block w-28 rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <label className="text-sm text-slate-600">
              Highest
              <input
                type="number"
                min="0"
                inputMode="decimal"
                value={max}
                onChange={(e) => setMax(e.target.value)}
                className="mt-1 block w-28 rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            The group plans for the lowest &ldquo;highest&rdquo; so nobody is priced out.
          </p>
        </fieldset>

        <fieldset>
          <legend className="text-sm font-medium text-slate-800">How much do you care about…</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {INTERESTS.map(([key, label]) => (
              <label key={key} className="flex items-center justify-between gap-3 text-sm text-slate-700">
                {label}
                <select
                  aria-label={`${label} weight`}
                  value={weights[key] ?? 0}
                  onChange={(e) => setWeights({ ...weights, [key]: Number(e.target.value) })}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-1.5"
                >
                  {WEIGHTS.map(([value, text]) => (
                    <option key={value} value={value}>
                      {text}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
        </fieldset>

        <label className="block text-sm font-medium text-slate-800">
          Must-dos
          <span className="block text-xs font-normal text-slate-500">
            Places you will not skip, one per line. Everyone&apos;s must-dos go in the plan.
          </span>
          <textarea
            value={mustDos}
            onChange={(e) => setMustDos(e.target.value)}
            rows={3}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-normal"
          />
        </label>

        <label className="block text-sm font-medium text-slate-800">
          Dealbreakers
          <span className="block text-xs font-normal text-slate-500">
            Anything you refuse, separated by commas: a topic (nightlife), a kind of place (zoo) or
            a name. Nothing like it will be planned for anyone.
          </span>
          <input
            value={dealbreakers}
            onChange={(e) => setDealbreakers(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-normal"
          />
        </label>

        {error && (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        )}
        <PrimaryButton type="submit" disabled={busy}>
          {busy ? "Saving…" : saved ? "Update my preferences" : "Save my preferences"}
        </PrimaryButton>
      </form>
    </Card>
  );
}
