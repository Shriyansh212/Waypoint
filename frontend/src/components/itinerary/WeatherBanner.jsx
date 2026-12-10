import { useState } from "react";
import { PrimaryButton, SecondaryButton } from "../ui";
import { formatTime } from "../../lib/format";

/**
 * Rain is likely while an outdoor stop is scheduled. With a proposal: a swap the traveller can
 * accept (applied through the normal edit, so it is re-checked and can be undone) or reject.
 * Without one: just say so. Nothing here changes the plan by itself.
 */
export default function WeatherBanner({ weather, edits, onAccept, onDismiss }) {
  const [busy, setBusy] = useState(false);
  if (!weather || !["proposal", "no_fix"].includes(weather.status)) return null;

  const guessed = (id) => weather.tags?.[id]?.source === "inferred";
  const wetList = (
    <ul className="mt-1 list-disc break-words pl-5">
      {weather.wet.map((w) => (
        <li key={w.place_id}>
          {w.name}: day {w.day} at {formatTime(w.start)}, {w.rain_pct}% chance of rain
          {guessed(w.place_id) && " (we guessed this is an outdoor place)"}
        </li>
      ))}
    </ul>
  );

  if (weather.status === "no_fix") {
    return (
      <section
        aria-label="Weather"
        className="mb-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950"
      >
        <p className="font-medium">{weather.message}</p>
        {wetList}
      </section>
    );
  }

  const { proposal } = weather;
  const run = async (fn) => {
    setBusy(true);
    try {
      await fn();
    } finally {
      setBusy(false);
    }
  };
  return (
    <section
      aria-label="Weather swap"
      className="mb-4 rounded-lg border border-sky-300 bg-sky-50 p-4 text-sm text-sky-950"
    >
      <h2 className="font-semibold">{weather.message} Want to swap things around?</h2>
      {wetList}
      <p className="mt-3 font-medium">Suggested swap:</p>
      <ul className="mt-1 list-disc break-words pl-5">
        {proposal.lines.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-sky-900">
        {proposal.still_wet === 0
          ? "No outdoor stop would be in the rain."
          : `${proposal.still_wet} outdoor stop(s) would still be at risk.`}{" "}
        Checks after the swap: {proposal.checks_passed} of {proposal.checks_total} pass. Rain chances
        are forecasts and can change.
      </p>
      <div className="mt-3 flex gap-2">
        <PrimaryButton
          className="!py-1.5"
          disabled={busy || edits.checking}
          onClick={() => run(() => onAccept(proposal.operations))}
        >
          Accept swap
        </PrimaryButton>
        <SecondaryButton className="!py-1.5" disabled={busy || edits.checking} onClick={() => run(onDismiss)}>
          No thanks
        </SecondaryButton>
      </div>
    </section>
  );
}
