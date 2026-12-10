// How a place without a photo is shown: a category (label, icon, colour) worked out from its
// name and its Geoapify categories. No network calls, so it is the same everywhere.

const ICONS = {
  fort: "M3 21V8l3 2V6l3 2V4l3 2 3-2v4l3-2v4l3-2v13M3 21h18M10 21v-5a2 2 0 0 1 4 0v5",
  museum: "M3 21h18M5 21V10M9 21V10M15 21V10M19 21V10M3 10l9-6 9 6",
  food: "M7 3v8a2 2 0 0 0 2 2v8M5 3v6M9 3v6M17 21V3c-2 1-3.5 3.5-3.5 7 0 2 1 3 3.5 3",
  cafe: "M4 8h12v5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V8zM16 9h2a2 2 0 0 1 0 4h-2M7 3v2M11 3v2",
  market: "M5 8h14l-1 12H6L5 8zM9 8a3 3 0 0 1 6 0",
  worship: "M12 3a5 5 0 0 0-5 5v1h10V8a5 5 0 0 0-5-5zM4 21h16M6 9v12M18 9v12M10 21v-5h4v5",
  nature: "M3 20l6-10 4 6 3-4 5 8H3z",
  night: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z",
  history: "M6 21V4h10l-2 4 2 4H6M6 21h0",
  place: "M12 21s7-6 7-11a7 7 0 0 0-14 0c0 5 7 11 7 11zM12 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
};

// Tailwind needs whole class names, so each tone lists them out.
const TONES = {
  amber: { bg: "from-amber-50 to-orange-100", iconBg: "bg-amber-500", text: "text-amber-900", chip: "bg-amber-100 text-amber-800" },
  violet: { bg: "from-violet-50 to-fuchsia-100", iconBg: "bg-violet-500", text: "text-violet-900", chip: "bg-violet-100 text-violet-800" },
  rose: { bg: "from-rose-50 to-orange-100", iconBg: "bg-rose-500", text: "text-rose-900", chip: "bg-rose-100 text-rose-800" },
  emerald: { bg: "from-emerald-50 to-lime-100", iconBg: "bg-emerald-600", text: "text-emerald-900", chip: "bg-emerald-100 text-emerald-800" },
  teal: { bg: "from-teal-50 to-cyan-100", iconBg: "bg-teal-600", text: "text-teal-900", chip: "bg-teal-100 text-teal-800" },
  indigo: { bg: "from-indigo-50 to-sky-100", iconBg: "bg-indigo-500", text: "text-indigo-900", chip: "bg-indigo-100 text-indigo-800" },
  slate: { bg: "from-slate-50 to-sky-100", iconBg: "bg-sky-600", text: "text-slate-900", chip: "bg-sky-100 text-sky-800" },
};

const KINDS = {
  fort: { label: "Fort & palace", icon: ICONS.fort, tone: "amber" },
  museum: { label: "Museum & art", icon: ICONS.museum, tone: "violet" },
  food: { label: "Food", icon: ICONS.food, tone: "rose" },
  cafe: { label: "Café", icon: ICONS.cafe, tone: "rose" },
  market: { label: "Market", icon: ICONS.market, tone: "emerald" },
  worship: { label: "Temple & worship", icon: ICONS.worship, tone: "teal" },
  nature: { label: "Nature & views", icon: ICONS.nature, tone: "emerald" },
  night: { label: "Nightlife", icon: ICONS.night, tone: "indigo" },
  history: { label: "Historic site", icon: ICONS.history, tone: "amber" },
  place: { label: "Stop", icon: ICONS.place, tone: "slate" },
};

const BY_NAME = [
  [/\b(fort|qila|palace|mahal|castle|haveli)\b/i, "fort"],
  [/\b(museum|gallery|art)\b/i, "museum"],
  [/\b(cafe|café|coffee|bakery|chai)\b/i, "cafe"],
  [/\b(market|bazaar|bazar|chowk|mall)\b/i, "market"],
  [/\b(temple|mandir|masjid|mosque|church|gurdwara|dargah|ghat|stupa)\b/i, "worship"],
  [/\b(park|garden|lake|hill|viewpoint|point|beach)\b/i, "nature"],
];

const BY_CATEGORY = [
  ["catering.cafe", "cafe"],
  ["catering", "food"],
  ["commercial", "market"],
  ["religion", "worship"],
  ["building.place_of_worship", "worship"],
  ["entertainment.museum", "museum"],
  ["entertainment", "museum"],
  ["tourism.sights.castle", "fort"],
  ["tourism.sights.fort", "fort"],
  ["nightlife", "night"],
  ["natural", "nature"],
  ["leisure", "nature"],
  ["tourism.attraction.viewpoint", "nature"],
  ["building.historic", "history"],
  ["tourism.sights", "history"],
];

export function placeKind(name = "", categories = []) {
  for (const [pattern, kind] of BY_NAME) if (pattern.test(name)) return decorate(kind);
  for (const [prefix, kind] of BY_CATEGORY) {
    if (categories.some((c) => c === prefix || c.startsWith(`${prefix}.`))) return decorate(kind);
  }
  return decorate("place");
}

function decorate(key) {
  const kind = KINDS[key];
  return { key, label: kind.label, iconPath: kind.icon, ...TONES[kind.tone] };
}

/** The OpenStreetMap tile that holds a point, and where in that 256px tile the point falls. */
export function tileFor(lat, lon, zoom = 15) {
  const n = 2 ** zoom;
  const x = ((lon + 180) / 360) * n;
  const rad = (lat * Math.PI) / 180;
  const y = ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n;
  const tx = Math.floor(x);
  const ty = Math.floor(y);
  return { zoom, tx, ty, px: (x - tx) * 256, py: (y - ty) * 256 };
}
