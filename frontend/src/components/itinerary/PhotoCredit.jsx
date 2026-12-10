import { useState } from "react";
import { safeUrl } from "../../lib/safe";
import { placeKind, tileFor } from "../../lib/placeStyle";

/** Some Commons authors are a bare profile URL; show a readable name instead of the address. */
function creditName(author) {
  const text = String(author || "").trim();
  if (!/^https?:\/\//i.test(text)) return text || "Unknown";
  try {
    const url = new URL(text);
    const handle = url.pathname.split("/").filter(Boolean)[1] || url.pathname.split("/").filter(Boolean)[0];
    return handle ? decodeURIComponent(handle) : url.hostname.replace(/^www\./, "");
  } catch {
    return "Unknown";
  }
}

/** A small map of where the place is: one OpenStreetMap tile and a pin, no API key or lookup. */
function MiniMap({ lat, lon }) {
  const { zoom, tx, ty, px, py } = tileFor(lat, lon);
  return (
    <div
      aria-hidden="true"
      className="relative size-24 shrink-0 overflow-hidden rounded-xl border border-white/80 bg-slate-100 shadow-sm sm:size-28"
    >
      <img
        src={`https://tile.openstreetmap.org/${zoom}/${tx}/${ty}.png`}
        alt=""
        loading="lazy"
        width="256"
        height="256"
        className="absolute max-w-none"
        style={{ left: `calc(50% - ${px}px)`, top: `calc(50% - ${py}px)` }}
      />
      <span className="absolute left-1/2 top-1/2 size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-red-500 shadow" />
    </div>
  );
}

/** Stands in for a photo: the kind of place (icon and colour), its name, and where it is. */
function PlaceFallback({ name, place }) {
  const kind = placeKind(name, place?.categories ?? []);
  const hasPoint = Number.isFinite(place?.lat) && Number.isFinite(place?.lon);
  return (
    <div
      data-testid="photo-fallback"
      className={`flex items-center gap-4 bg-gradient-to-br px-4 py-4 ${kind.bg}`}
    >
      <div className="min-w-0 flex-1">
        <span
          aria-hidden="true"
          className={`grid size-11 place-items-center rounded-2xl text-white shadow-sm ${kind.iconBg}`}
        >
          <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d={kind.iconPath} />
          </svg>
        </span>
        <p className={`mt-2 break-words font-display text-lg font-semibold leading-snug ${kind.text}`}>{name}</p>
        <span className={`mt-1 inline-block rounded-full px-2 py-0.5 text-xs font-medium ${kind.chip}`}>
          {kind.label}
        </span>
      </div>
      {hasPoint && <MiniMap lat={place.lat} lon={place.lon} />}
    </div>
  );
}

/** A photo with its credit; without one, a category card with a map preview (when a place is given). */
export function StopPhoto({ photo, name, place, compact = false }) {
  const [failed, setFailed] = useState(false);
  const src = photo && safeUrl(photo.url);
  if (!src || failed) return place ? <PlaceFallback name={name} place={place} /> : null;
  const source = safeUrl(photo.source_url);
  const licence = safeUrl(photo.license_url);
  return (
    <figure className="relative">
      <img
        src={src}
        alt={name}
        loading="lazy"
        onError={() => setFailed(true)}
        className={`w-full bg-slate-100 object-cover ${compact ? "h-44 sm:h-36" : "h-44 sm:h-52"}`}
      />
      <figcaption className="absolute inset-x-0 bottom-0 truncate bg-gradient-to-t from-black/75 to-transparent px-3 pb-1.5 pt-6 text-[11px] text-white/90">
        Photo: {creditName(photo.author)} ·{" "}
        {licence ? (
          <a href={licence} target="_blank" rel="noopener noreferrer" className="underline">
            {photo.license}
          </a>
        ) : (
          photo.license
        )}{" "}
        ·{" "}
        {source ? (
          <a href={source} target="_blank" rel="noopener noreferrer" className="underline">
            Wikimedia Commons
          </a>
        ) : (
          "Wikimedia Commons"
        )}
      </figcaption>
    </figure>
  );
}
