import { useRef, useState } from "react";
import { ApiError, shareTrip, unshareTrip } from "../../api";
import { PrimaryButton, SecondaryButton, Spinner } from "../ui";

/** Creates, copies and turns off the read-only link for a finished trip. */
export default function ShareControls({ tripId, initialShareId }) {
  const [shareId, setShareId] = useState(initialShareId ?? null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [copied, setCopied] = useState(false);
  const input = useRef(null);

  const url = shareId ? `${window.location.origin}/s/${shareId}` : "";

  const guard = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const openPanel = () => {
    setOpen((o) => !o);
    if (!shareId) guard(async () => setShareId((await shareTrip(tripId)).share_id));
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      // Clipboard access can be refused (http, permissions): select the text so Ctrl+C works.
      input.current?.select();
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const stop = () =>
    guard(async () => {
      await unshareTrip(tripId);
      setShareId(null);
      setOpen(false);
    });

  return (
    <div className="relative">
      <SecondaryButton onClick={openPanel} aria-expanded={open}>
        Share
      </SecondaryButton>
      {open && (
        <div className="absolute right-0 z-[1000] mt-2 w-[min(22rem,calc(100vw-2rem))] rounded-xl border border-slate-200 bg-white p-4 shadow-lg">
          <h2 className="text-sm font-semibold text-slate-900">Share this itinerary</h2>
          <p className="mt-1 text-xs text-slate-600">
            Anyone with the link can view this plan, but not change it. Your usage and search details
            are not included.
          </p>
          {busy && !shareId && (
            <div className="mt-3 flex items-center gap-2 text-sm text-slate-600">
              <Spinner className="size-4" /> Creating link…
            </div>
          )}
          {shareId && (
            <div className="mt-3 flex gap-2">
              <input
                ref={input}
                readOnly
                value={url}
                aria-label="Share link"
                onFocus={(e) => e.target.select()}
                className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-slate-50 px-2 py-1.5 text-sm text-slate-800"
              />
              <PrimaryButton onClick={copy} className="shrink-0">
                {copied ? "Copied" : "Copy"}
              </PrimaryButton>
            </div>
          )}
          {error && (
            <p role="alert" className="mt-2 text-sm text-red-700">
              {error}
            </p>
          )}
          {shareId && (
            <button
              type="button"
              onClick={stop}
              disabled={busy}
              className="mt-3 text-sm text-red-700 underline disabled:opacity-50"
            >
              Stop sharing
            </button>
          )}
        </div>
      )}
    </div>
  );
}
