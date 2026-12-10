import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, createTrip, searchCities, searchPlaces, waitForBackend } from "../api";
import Autocomplete from "../components/Autocomplete";
import CityList, { MAX_NIGHTS, newLeg } from "../components/CityList";
import DemoTrips from "../components/DemoTrips";
import { quotaText, useQuota } from "../hooks/useQuota";
import { Card, ErrorState, Page, PrimaryButton, Spinner } from "../components/ui";
import { useBackendStatus } from "../hooks/useBackendStatus";
import { inrToUsd } from "../lib/currency";
import { addDaysIso, daysBetween, formatDay, todayIso } from "../lib/format";
import { INTERESTS } from "../lib/interests";

const MAX_DAYS = 14;
const MAX_MUST_DOS = 10;



const PACES = [
  ["relaxed", "Relaxed", "About 3 stops a day"],
  ["balanced", "Balanced", "4 to 5 stops a day"],
  ["packed", "Packed", "6 stops a day"],
];

// "Jaipur" + "Jaipur, RJ, India" -> "Jaipur, RJ, India"; "Paris" + "France" -> "Paris, France"
function destinationName(city) {
  if (!city.subtitle) return city.title;
  return city.subtitle.toLowerCase().startsWith(city.title.toLowerCase())
    ? city.subtitle
    : `${city.title}, ${city.subtitle}`;
}

const totalNights = (legs) => legs.reduce((sum, l) => sum + (Number(l.nights) || 0), 0);

function validate(form) {
  const errors = {};
  if (form.multi) {
    // Cities in order; the trip runs from the start date for the sum of the nights.
    if (!form.start) errors.dates = "Choose a start date.";
    else if (form.start < todayIso()) errors.dates = "The trip cannot start in the past.";
    const perCity = form.legs.map((l) => {
      const n = Number(l.nights);
      if (!l.city) return "Pick a city from the list.";
      if (!Number.isInteger(n) || n < 1 || n > MAX_NIGHTS) return `Nights must be 1 to ${MAX_NIGHTS}.`;
      return null;
    });
    if (perCity.some(Boolean)) errors.legs = perCity;
    const names = form.legs.map((l) => l.city?.title?.toLowerCase());
    if (names.some((n, i) => n && n === names[i + 1])) {
      errors.cities = "Two neighbouring cities are the same.";
    }
    if (!errors.dates && totalNights(form.legs) + 1 > MAX_DAYS) {
      errors.dates = `Trips are limited to ${MAX_DAYS} days; these nights make ${totalNights(form.legs) + 1}.`;
    }
  } else {
    if (!form.city) errors.city = "Pick a destination from the list.";
    if (!form.start || !form.end) {
      errors.dates = "Choose both a start and an end date.";
    } else if (form.start < todayIso()) {
      errors.dates = "The trip cannot start in the past.";
    } else if (form.end < form.start) {
      errors.dates = "The end date must not be before the start date.";
    } else if (daysBetween(form.start, form.end) > MAX_DAYS) {
      errors.dates = `Trips are limited to ${MAX_DAYS} days.`;
    }
  }
  const travellers = Number(form.travellers);
  if (!Number.isInteger(travellers) || travellers < 1 || travellers > 20) {
    errors.travellers = "Enter a whole number from 1 to 20.";
  }
  if (form.budget !== "" && !(Number(form.budget) > 0)) {
    errors.budget = "Enter an amount above zero, or leave it empty.";
  }
  if (form.interests.length === 0) errors.interests = "Choose at least one interest.";
  return errors;
}

function Field({ label, htmlFor, error, hint, children }) {
  return (
    <div>
      <label htmlFor={htmlFor} className="block text-sm font-medium text-slate-700">
        {label}
      </label>
      <div className="mt-1">{children}</div>
      {hint && !error && <p className="mt-1 text-xs text-slate-500">{hint}</p>}
      {error && (
        <p role="alert" className="mt-1 text-sm text-red-700">
          {error}
        </p>
      )}
    </div>
  );
}

const input =
  "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-200";

function BackendBanner({ status, retry }) {
  if (status === "ready" || status === "checking") return null;
  if (status === "waking") {
    return (
      <div
        role="status"
        className="mt-6 flex items-center gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
      >
        <Spinner />
        <span>
          The planner is waking up, which can take up to a minute. You can fill in the form
          meanwhile, and the example trips above work right now.
        </span>
      </div>
    );
  }
  return (
    <div
      role="alert"
      className="mt-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900"
    >
      <span>The planner is not answering. The example trips above still work.</span>
      <button type="button" onClick={retry} className="font-medium underline">
        Check again
      </button>
    </div>
  );
}

export default function NewTrip() {
  const navigate = useNavigate();
  const [form, setForm] = useState({
    city: null,
    start: "",
    end: "",
    travellers: "1",
    budget: "",
    interests: ["history", "food"],
    pace: "balanced",
    mustDos: [],
    multi: false,
    legs: [newLeg(), newLeg()],
  });
  const [submitted, setSubmitted] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [serverError, setServerError] = useState(null);
  const backend = useBackendStatus();
  const { quota, refresh } = useQuota();
  const outOfPlans = quota !== null && quota.remaining === 0;

  // Derived, so a message disappears as soon as the field is fixed.
  const errors = submitted ? validate(form) : {};
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const toggleInterest = (key) =>
    set({
      interests: form.interests.includes(key)
        ? form.interests.filter((k) => k !== key)
        : [...form.interests, key],
    });

  const onSubmit = async (e) => {
    e.preventDefault();
    setSubmitted(true);
    setServerError(null);
    if (Object.keys(validate(form)).length) return;

    setSubmitting(true);
    try {
      // A sleeping host answers the POST only after it wakes, and a long hang looks like a
      // freeze. Wait for /health first so the button can say what is happening.
      if (backend.status !== "ready" && !(await waitForBackend({ timeoutMs: 90000 }))) {
        throw new ApiError("The planner is not answering right now. Try again in a minute.", 0);
      }
      const common = {
        start_date: form.start,
        travellers: Number(form.travellers),
        budget: form.budget === "" ? null : inrToUsd(Number(form.budget)), // typed in rupees
        interests: form.interests,
        pace: form.pace,
      };
      const { id } = await createTrip(
        form.multi
          ? {
              ...common,
              legs: form.legs.map((l) => ({ city: destinationName(l.city), nights: Number(l.nights) })),
            }
          : {
              ...common,
              destination: destinationName(form.city),
              end_date: form.end,
              must_do: form.mustDos.map((m) => m.title),
            },
      );
      refresh(); // the allowance went down by one
      navigate(`/trips/${id}/generating`);
    } catch (err) {
      setServerError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setSubmitting(false);
      if (err instanceof ApiError && err.status === 429) refresh();
    }
  };

  return (
    <Page roomy>
      <section className="hero-card relative overflow-hidden rounded-3xl px-6 py-8 sm:px-10 sm:py-12">
        <svg
          aria-hidden="true"
          viewBox="0 0 400 200"
          className="pointer-events-none absolute -right-8 -top-4 hidden h-48 w-96 text-white/25 sm:block"
          fill="none"
        >
          <path
            d="M10 170c60-10 40-90 110-90s50 70 120 60 40-100 150-110"
            stroke="currentColor"
            strokeWidth="3"
            strokeDasharray="2 9"
            strokeLinecap="round"
          />
          <circle cx="10" cy="170" r="7" fill="currentColor" />
          <circle cx="390" cy="30" r="9" fill="currentColor" />
        </svg>
        <h1 className="relative text-4xl font-semibold tracking-tight text-white sm:text-5xl">
          Plan a trip
        </h1>
        <p className="relative mt-3 max-w-xl text-lg leading-relaxed text-sky-50">
          Tell us where and when. We build a day-by-day plan and check it against opening hours and
          travel times.
        </p>
        <ul className="relative mt-6 flex flex-wrap gap-2 text-sm font-medium text-white">
          {["1. Pick a city and dates", "2. Get a checked plan", "3. Tweak it by chat"].map((s) => (
            <li key={s} className="rounded-full bg-white/15 px-3 py-1.5 ring-1 ring-white/25">
              {s}
            </li>
          ))}
        </ul>
      </section>

      <BackendBanner status={backend.status} retry={backend.retry} />

      <form onSubmit={onSubmit} noValidate className="mt-8 grid gap-6 lg:grid-cols-2 lg:items-start">
        {serverError && (
          <ErrorState className="lg:col-span-2" title="We could not start your trip" message={serverError} />
        )}

        <Card className="lg:row-span-2">
          <div className="space-y-5">
            <label className="flex items-center gap-2 text-sm text-slate-700">
              <input
                type="checkbox"
                checked={form.multi}
                onChange={(e) =>
                  set({
                    multi: e.target.checked,
                    legs: e.target.checked && form.city ? [newLeg(form.city), newLeg()] : form.legs,
                  })
                }
                className="size-4 rounded border-slate-300"
              />
              Visit more than one city
            </label>

            {form.multi ? (
              <>
                <fieldset>
                  <legend className="block text-sm font-medium text-slate-700">Cities, in order</legend>
                  <div className="mt-1">
                    <CityList
                      legs={form.legs}
                      onChange={(legs) => set({ legs })}
                      errors={errors.legs ?? []}
                    />
                  </div>
                  {errors.cities && (
                    <p role="alert" className="mt-1 text-sm text-red-700">
                      {errors.cities}
                    </p>
                  )}
                </fieldset>
                <div>
                  <label htmlFor="multi-start" className="block text-sm font-medium text-slate-700">
                    Start date
                  </label>
                  <input
                    id="multi-start"
                    type="date"
                    min={todayIso()}
                    value={form.start}
                    onChange={(e) => set({ start: e.target.value })}
                    className={`mt-1 ${input}`}
                  />
                  {form.start && !errors.dates && (
                    <p className="mt-1 text-xs text-slate-500">
                      Ends {formatDay(addDaysIso(form.start, totalNights(form.legs)))} ·{" "}
                      {totalNights(form.legs) + 1} days. Each move between cities takes part of a day.
                    </p>
                  )}
                  {errors.dates && (
                    <p role="alert" className="mt-1 text-sm text-red-700">
                      {errors.dates}
                    </p>
                  )}
                </div>
              </>
            ) : (
              <>
            <div>
                <Autocomplete
                  label="Destination"
                  placeholder="Start typing a city"
                  search={searchCities}
                  selected={form.city}
                  onSelect={(city) => set({ city, mustDos: [] })}
                />
                {errors.city && (
                  <p role="alert" className="mt-1 text-sm text-red-700">
                    {errors.city}
                  </p>
                )}
              </div>
  
              <fieldset>
                <legend className="block text-sm font-medium text-slate-700">Dates</legend>
                <div className="mt-1 grid grid-cols-2 gap-3">
                  <input
                    type="date"
                    aria-label="Start date"
                    min={todayIso()}
                    value={form.start}
                    onChange={(e) =>
                      set({ start: e.target.value, end: form.end < e.target.value ? "" : form.end })
                    }
                    className={input}
                  />
                  <input
                    type="date"
                    aria-label="End date"
                    min={form.start || todayIso()}
                    value={form.end}
                    onChange={(e) => set({ end: e.target.value })}
                    className={input}
                  />
                </div>
                {form.start && form.end && !errors.dates && form.end >= form.start && (
                  <p className="mt-1 text-xs text-slate-500">
                    {daysBetween(form.start, form.end)} day(s)
                  </p>
                )}
                {errors.dates && (
                  <p role="alert" className="mt-1 text-sm text-red-700">
                    {errors.dates}
                  </p>
                )}
              </fieldset>
              </>
            )}

            <div className="grid grid-cols-2 gap-3">
              <Field label="Travellers" htmlFor="travellers" error={errors.travellers}>
                <input
                  id="travellers"
                  type="number"
                  min="1"
                  max="20"
                  inputMode="numeric"
                  value={form.travellers}
                  onChange={(e) => set({ travellers: e.target.value })}
                  className={input}
                />
              </Field>
              <Field
                label="Budget (₹, optional)"
                htmlFor="budget"
                error={errors.budget}
                hint="Whole trip. Costs in the plan are estimates."
              >
                <input
                  id="budget"
                  type="number"
                  min="1"
                  inputMode="decimal"
                  placeholder="No limit"
                  value={form.budget}
                  onChange={(e) => set({ budget: e.target.value })}
                  className={input}
                />
              </Field>
            </div>
          </div>
        </Card>

        <Card title="Interests">
          <div className="flex flex-wrap gap-2" role="group" aria-label="Interests">
            {INTERESTS.map(([key, label]) => {
              const on = form.interests.includes(key);
              return (
                <button
                  key={key}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggleInterest(key)}
                  className={`rounded-full border px-3 py-1.5 text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 ${
                    on
                      ? "border-sky-600 bg-sky-600 text-white"
                      : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>
          {errors.interests && (
            <p role="alert" className="mt-2 text-sm text-red-700">
              {errors.interests}
            </p>
          )}
        </Card>

        <Card title="Pace">
          <div role="radiogroup" aria-label="Pace" className="grid gap-3 sm:grid-cols-3">
            {PACES.map(([key, label, detail]) => {
              const on = form.pace === key;
              return (
                <button
                  key={key}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  onClick={() => set({ pace: key })}
                  className={`rounded-xl border p-3 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 ${
                    on ? "border-sky-600 bg-sky-50 ring-1 ring-sky-600" : "border-slate-300 bg-white hover:bg-slate-50"
                  }`}
                >
                  <div className="text-sm font-medium text-slate-900">{label}</div>
                  <div className="text-xs text-slate-500">{detail}</div>
                </button>
              );
            })}
          </div>
        </Card>

        {!form.multi && (
        <Card title="Must-dos (optional)" className="lg:col-span-2">
          <Autocomplete
            label="Search places in the city"
            placeholder={form.city ? `Search in ${form.city.title}` : "Choose a destination first"}
            disabled={!form.city || form.mustDos.length >= MAX_MUST_DOS}
            searchKey={form.city ? `${form.city.lat},${form.city.lon}` : ""}
            search={(q, signal) => searchPlaces(q, form.city.lat, form.city.lon, signal)}
            clearOnSelect
            onSelect={(place) => {
              if (!place) return;
              if (form.mustDos.some((m) => m.title === place.title)) return;
              set({ mustDos: [...form.mustDos, place] });
            }}
            hint={
              form.mustDos.length >= MAX_MUST_DOS
                ? `You can add up to ${MAX_MUST_DOS}.`
                : "We always try to fit these in, and tell you if one is closed on your dates."
            }
          />
          {form.mustDos.length > 0 && (
            <ul className="mt-3 flex flex-wrap gap-2">
              {form.mustDos.map((place) => (
                <li
                  key={place.title}
                  className="flex items-center gap-1 rounded-full bg-slate-100 py-1 pl-3 pr-1 text-sm text-slate-800"
                >
                  {place.title}
                  <button
                    type="button"
                    aria-label={`Remove ${place.title}`}
                    onClick={() => set({ mustDos: form.mustDos.filter((m) => m !== place) })}
                    className="grid size-6 place-items-center rounded-full text-slate-500 hover:bg-slate-200"
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
        )}

        <div className="flex items-center justify-end gap-3 lg:col-span-2">
          {quota && (
            <span
              data-testid="plans-left"
              className={`mr-auto text-sm ${outOfPlans ? "text-red-700" : "text-slate-600"}`}
            >
              {quotaText(quota)}
              {outOfPlans && " · they reset at midnight UTC"}
            </span>
          )}
          {submitting && <Spinner />}
          <PrimaryButton type="submit" disabled={submitting || outOfPlans} className="px-6 py-2.5">
            {submitting
              ? backend.status === "ready"
                ? "Starting…"
                : "Waking the planner…"
              : "Plan my trip"}
          </PrimaryButton>
        </div>
      </form>

      <Link
        to="/groups/new"
        className="group mt-10 flex items-center gap-4 rounded-2xl border border-amber-200 bg-amber-50 px-5 py-4 shadow-sm transition hover:-translate-y-0.5 hover:border-amber-400 hover:shadow-md"
      >
        <span
          aria-hidden="true"
          className="grid size-11 shrink-0 place-items-center rounded-xl bg-amber-500 text-xl text-white"
        >
          ⚑
        </span>
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-slate-900">Plan a group trip</span>
          <span className="block text-sm text-slate-600">
            Going with friends? Everyone adds their own wishes through one invite link.
          </span>
        </span>
        <span
          aria-hidden="true"
          className="text-lg text-amber-700 transition-transform group-hover:translate-x-1"
        >
          →
        </span>
      </Link>

      <DemoTrips />
    </Page>
  );
}
