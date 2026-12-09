import { PrimaryButton, SecondaryButton, Spinner } from "../ui";

/**
 * What the last edit did: re-checking, updated, undone, failed, or refused with a way out.
 * A refused edit changed nothing, and says so.
 */
export default function EditStatus({ edits }) {
  const { phase, rejection, ops, error, dismiss, run, checking } = edits;
  if (phase === "idle") return null;

  if (phase === "checking") {
    return (
      <div className="mb-4 flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 px-4 py-2 text-sm text-sky-900">
        <Spinner className="size-4" /> <span>Re-checking your plan…</span>
      </div>
    );
  }

  if (phase === "updated" || phase === "undone") {
    return (
      <div
        role="status"
        className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2 text-sm text-emerald-900"
      >
        <span>
          {phase === "undone" ? "Went back to the previous plan." : "Plan updated."} Times and checks
          were recalculated.
        </span>
        <button type="button" onClick={dismiss} className="font-medium underline">
          Dismiss
        </button>
      </div>
    );
  }

  if (phase === "error") {
    return (
      <div role="alert" className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-900">
        {error}{" "}
        <button type="button" onClick={dismiss} className="font-medium underline">
          Dismiss
        </button>
      </div>
    );
  }

  return (
    <div role="alert" className="mb-4 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
      <h2 className="font-semibold">That change does not fit, so your plan was not changed.</h2>
      <ul className="mt-2 list-disc break-words pl-5">
        {rejection.problems.map((p) => (
          <li key={p.place_id}>{p.message}</li>
        ))}
        {rejection.problems.length === 0 && <li>{rejection.detail}</li>}
        {rejection.violations.map((v) => (
          <li key={`${v.code}-${v.item}-${v.day}`}>{v.message}</li>
        ))}
      </ul>
      {rejection.suggestions.length > 0 ? (
        <div className="mt-3">
          <p className="font-medium">Something that would work:</p>
          <ul className="mt-1 space-y-2">
            {rejection.suggestions.map((s) => (
              <li key={s.message} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 break-words">{s.message}</span>
                <PrimaryButton className="!py-1" onClick={() => run([s.operation, ...ops])} disabled={checking}>
                  Apply this fix and my change
                </PrimaryButton>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="mt-2">No simple fix was found. Try a different day or time.</p>
      )}
      <SecondaryButton className="mt-3" onClick={dismiss}>
        Keep my plan as it was
      </SecondaryButton>
    </div>
  );
}
