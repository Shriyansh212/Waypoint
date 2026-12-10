import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError, createGroup } from "../api";
import { Card, Page, PrimaryButton } from "../components/ui";
import { rememberedToken } from "../hooks/useGroup";
import { addDaysIso, todayIso } from "../lib/format";

const field = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2";

/** The organiser starts a group trip: where, when, and their own name. */
export default function NewGroup() {
  const navigate = useNavigate();
  const [form, setForm] = useState({
    name: "",
    destination: "",
    start_date: addDaysIso(todayIso(), 14),
    end_date: addDaysIso(todayIso(), 16),
    pace: "balanced",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));

  const submit = async (event) => {
    event.preventDefault();
    if (!form.name.trim() || !form.destination.trim()) {
      return setError("Add your name and a destination.");
    }
    if (form.end_date < form.start_date) return setError("The trip ends before it starts.");
    setBusy(true);
    setError(null);
    try {
      const made = await createGroup(form);
      rememberedToken(made.id, made.organiser_token);
      navigate(`/groups/${made.id}?t=${encodeURIComponent(made.organiser_token)}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setBusy(false);
    }
  };

  return (
    <Page>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-900">Plan a group trip</h1>
      <p className="mt-2 text-slate-600">
        You choose where and when. Then you share one link: each person adds their budget,
        interests, must-dos and dealbreakers, and we plan a trip that works for everyone. Nobody
        needs an account.
      </p>
      <form onSubmit={submit} noValidate className="mt-8" aria-label="New group trip">
        <Card>
          <div className="space-y-4">
            <label className="block text-sm font-medium text-slate-800">
              Your name
              <input value={form.name} onChange={(e) => set({ name: e.target.value })} className={field} />
            </label>
            <label className="block text-sm font-medium text-slate-800">
              Destination
              <input
                value={form.destination}
                onChange={(e) => set({ destination: e.target.value })}
                placeholder="e.g. Jaipur"
                className={field}
              />
            </label>
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="block text-sm font-medium text-slate-800">
                From
                <input
                  type="date"
                  value={form.start_date}
                  min={todayIso()}
                  onChange={(e) => set({ start_date: e.target.value })}
                  className={field}
                />
              </label>
              <label className="block text-sm font-medium text-slate-800">
                To
                <input
                  type="date"
                  value={form.end_date}
                  min={form.start_date}
                  onChange={(e) => set({ end_date: e.target.value })}
                  className={field}
                />
              </label>
            </div>
            <label className="block text-sm font-medium text-slate-800">
              Pace
              <select value={form.pace} onChange={(e) => set({ pace: e.target.value })} className={field}>
                <option value="relaxed">Relaxed · about 3 stops a day</option>
                <option value="balanced">Balanced · 4 to 5 stops a day</option>
                <option value="packed">Packed · 6 stops a day</option>
              </select>
            </label>
            {error && (
              <p role="alert" className="text-sm text-red-700">
                {error}
              </p>
            )}
            <PrimaryButton type="submit" disabled={busy}>
              {busy ? "Creating…" : "Create the group"}
            </PrimaryButton>
          </div>
        </Card>
      </form>
    </Page>
  );
}
