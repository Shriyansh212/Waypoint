// "09:30:00" -> "9:30 AM"
export function formatTime(value) {
  if (!value) return "";
  const [h, m] = value.split(":").map(Number);
  const suffix = h >= 12 ? "PM" : "AM";
  return `${h % 12 === 0 ? 12 : h % 12}:${String(m).padStart(2, "0")} ${suffix}`;
}

// "2026-12-07" -> a local date (new Date("2026-12-07") would be UTC and can shift a day)
export function parseDay(value) {
  const [y, m, d] = value.slice(0, 10).split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function formatDay(value, options = { weekday: "short", month: "short", day: "numeric" }) {
  return parseDay(value).toLocaleDateString(undefined, options);
}

export function formatMinutes(total) {
  const n = Math.round(total);
  if (n < 60) return `${n} min`;
  const h = Math.floor(n / 60);
  const m = n % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

// Costs are estimates, so they are always shown with a "~".
export function formatEstimate(usd) {
  if (usd == null) return "unknown";
  if (usd === 0) return "free";
  return `~$${usd >= 10 ? Math.round(usd) : usd.toFixed(2).replace(/\.00$/, "")}`;
}

export function todayIso() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function daysBetween(startIso, endIso) {
  return Math.round((parseDay(endIso) - parseDay(startIso)) / 86400000) + 1;
}

// "2026-12-07" + 3 -> "2026-12-10"
export function addDaysIso(iso, n) {
  const d = parseDay(iso);
  d.setDate(d.getDate() + n);
  const pad = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
