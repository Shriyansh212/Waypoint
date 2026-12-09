import { useState } from "react";
import { safeUrl } from "../../lib/safe";

/** A photo with its credit, or nothing: a card without a picture is better than a grey box. */
export function StopPhoto({ photo, name }) {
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
        className="h-44 w-full bg-slate-100 object-cover sm:h-48"
      />
      <figcaption className="absolute inset-x-0 bottom-0 truncate bg-black/60 px-2 py-1 text-[11px] text-white">
        Photo: {photo.author} ·{" "}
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
