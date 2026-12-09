import { safeUrl } from "../../lib/safe";

export function StopPhoto({ photo, name }) {
  if (!photo) {
    return (
      <div className="grid h-24 w-full place-items-center rounded-t-xl bg-gradient-to-br from-slate-100 to-slate-200 text-sm text-slate-400">
        No photo available
      </div>
    );
  }
  const source = safeUrl(photo.source_url);
  const licence = safeUrl(photo.license_url);
  return (
    <figure className="relative">
      <img
        src={safeUrl(photo.url) ?? undefined}
        alt={name}
        loading="lazy"
        className="h-44 w-full rounded-t-xl bg-slate-100 object-cover"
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
