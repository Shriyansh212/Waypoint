import { useState } from "react";
import { safeUrl } from "../../lib/safe";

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

/** A photo with its credit, or nothing: a card without a picture is better than a grey box. */
export function StopPhoto({ photo, name, compact = false }) {
  const [failed, setFailed] = useState(false);
  const src = photo && safeUrl(photo.url);
  if (!src || failed) return null;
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
