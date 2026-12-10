import { formatMinutes, formatTime } from "./format";

// Mirrors backend/app/planning/transfers.py (BUFFER_MIN, MIN_USEFUL_WINDOW) and the default
// day window in backend/app/planning/scheduler.py. Only the wording depends on them: what was
// actually scheduled always comes from the backend.
const BUFFER_MIN = 60; // to reach the station before leaving; to reach the hotel after arriving
const MIN_USEFUL_WINDOW = 90; // a partial day shorter than this is not scheduled at all
const DAY_START_MIN = 9 * 60;
const DAY_END_MIN = 20 * 60;

const minutesOf = (t) => {
  const [h, m] = t.split(":").map(Number);
  return h * 60 + m;
};
const city = (name) => name.split(",")[0];

/**
 * Why a day with no stops has none, in plain language: an array of sentences (empty never; the
 * last one is always the general fallback). `transferIn` is the journey that ends on this day,
 * `transferOut` the one that starts on it; either may be null. `anyLeftOut` says whether some
 * places were left out of the whole plan.
 */
export function explainEmptyDay({ transferIn, transferOut, anyLeftOut = false }) {
  const reasons = [];

  if (transferIn) {
    const from = formatTime(transferIn.arrive);
    const free = DAY_END_MIN - (minutesOf(transferIn.arrive) + BUFFER_MIN);
    reasons.push(
      free < MIN_USEFUL_WINDOW
        ? `You reach ${city(transferIn.to_city)} around ${from}. After about an hour to get to your hotel there is ${
            free > 0 ? `only ${formatMinutes(free)}` : "no time"
          } left before evening, which is less than the ${formatMinutes(MIN_USEFUL_WINDOW)} needed to fit a sightseeing stop, so none is planned.`
        : `You reach ${city(transferIn.to_city)} around ${from}. About ${formatMinutes(free)} of the day remains after settling in, but no place on your list was open and fit in that time.`,
    );
  }

  if (transferOut) {
    const free = minutesOf(transferOut.depart) - BUFFER_MIN - DAY_START_MIN;
    reasons.push(
      free < MIN_USEFUL_WINDOW
        ? `You leave ${city(transferOut.from_city)} around ${formatTime(transferOut.depart)}, and about an hour before that goes on getting to the station or airport. That leaves ${
            free > 0 ? `only ${formatMinutes(free)}` : "no time"
          } in the morning, less than the ${formatMinutes(MIN_USEFUL_WINDOW)} needed to fit a sightseeing stop, so none is planned.`
        : `You leave ${city(transferOut.from_city)} around ${formatTime(transferOut.depart)}. About ${formatMinutes(free)} of the morning is free before that, but no place on your list was open and fit in that time.`,
    );
  }

  if (!transferIn && !transferOut) {
    reasons.push(
      anyLeftOut
        ? "None of the places you shortlisted could be scheduled on this day: they were closed on this weekday, or they fit better on other days within your pace. The places that did not fit anywhere are listed under Left out below."
        : "Every place you shortlisted is already on the other days, and none that was open on this day fit within your pace.",
    );
    reasons.push("It works as a rest day.");
  }
  return reasons;
}
