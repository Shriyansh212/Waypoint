import { Link, NavLink } from "react-router-dom";

export function Spinner({ className = "size-5" }) {
  return (
    <svg
      className={`${className} animate-spin text-sky-600`}
      viewBox="0 0 24 24"
      fill="none"
      role="status"
      aria-label="Loading"
    >
      <circle cx="12" cy="12" r="10" className="stroke-slate-200" strokeWidth="4" />
      <path d="M22 12a10 10 0 0 0-10-10" className="stroke-current" strokeWidth="4" strokeLinecap="round" />
    </svg>
  );
}

export function Card({ title, children, className = "", aside }) {
  return (
    <section className={`rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm sm:p-6 ${className}`}>
      {title && (
        <header className="mb-3 flex items-baseline justify-between gap-3">
          <h2 className="text-base font-semibold tracking-tight text-slate-900">{title}</h2>
          {aside}
        </header>
      )}
      {children}
    </section>
  );
}

export function Badge({ tone = "slate", children }) {
  const tones = {
    slate: "bg-slate-100 text-slate-700",
    amber: "bg-amber-100 text-amber-800",
    green: "bg-emerald-100 text-emerald-800",
    red: "bg-red-100 text-red-800",
    sky: "bg-sky-100 text-sky-800",
  };
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>
      {children}
    </span>
  );
}

export function EstimateTag() {
  return <Badge tone="sky">estimate</Badge>;
}

export function ErrorState({ title = "Something went wrong", message, action, className = "" }) {
  return (
    <div
      role="alert"
      className={`rounded-xl border border-red-200 bg-red-50 p-6 text-center ${className}`}
    >
      <h2 className="text-lg font-semibold text-red-900">{title}</h2>
      {message && <p className="mt-1 text-sm text-red-800">{message}</p>}
      {action && <div className="mt-4 flex justify-center gap-3">{action}</div>}
    </div>
  );
}

export function EmptyState({ title, message, action }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
      <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
      {message && <p className="mt-1 text-sm text-slate-600">{message}</p>}
      {action && <div className="mt-4 flex justify-center gap-3">{action}</div>}
    </div>
  );
}

export function LoadingPage({ label = "Loading…" }) {
  return (
    <div className="grid min-h-[50vh] place-items-center" aria-busy="true">
      <div className="w-full max-w-md space-y-4">
        <div className="flex items-center justify-center gap-3 text-slate-600">
          <Spinner />
          <span>{label}</span>
        </div>
        <div className="skeleton h-5 w-2/3 rounded-md" aria-hidden="true" />
        <div className="skeleton h-4 w-full rounded-md" aria-hidden="true" />
        <div className="skeleton h-28 w-full rounded-2xl" aria-hidden="true" />
      </div>
    </div>
  );
}

const button =
  "inline-flex min-h-11 items-center justify-center rounded-xl px-5 py-2 text-sm font-semibold transition-all duration-200 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500 focus-visible:ring-offset-2 active:translate-y-px";

export function PrimaryButton({ className = "", ...props }) {
  return (
    <button
      className={`${button} bg-sky-600 text-white shadow-sm shadow-sky-900/20 hover:-translate-y-px hover:bg-sky-700 hover:shadow-md disabled:cursor-not-allowed disabled:bg-slate-300 disabled:shadow-none ${className}`}
      {...props}
    />
  );
}

export function SecondaryLink({ to, children }) {
  return (
    <Link to={to} className={`${button} border border-slate-300 bg-white text-slate-800 shadow-sm hover:border-slate-400 hover:bg-slate-50`}>
      {children}
    </Link>
  );
}

/** A plain link to a file (e.g. a PDF) styled like SecondaryButton. */
export function SecondaryAnchor({ className = "", ...props }) {
  return (
    <a
      className={`${button} border border-slate-300 bg-white text-slate-800 shadow-sm hover:border-slate-400 hover:bg-slate-50 ${className}`}
      {...props}
    />
  );
}

export function SecondaryButton({ className = "", ...props }) {
  return (
    <button
      className={`${button} border border-slate-300 bg-white text-slate-800 shadow-sm hover:border-slate-400 hover:bg-slate-50 ${className}`}
      {...props}
    />
  );
}

/** The mark: a short route with a start dot and an end pin, drawn once on page load. */
function Mark() {
  return (
    <svg viewBox="0 0 28 28" className="size-7 shrink-0" fill="none" aria-hidden="true">
      <rect width="28" height="28" rx="8" className="fill-sky-700" />
      <circle cx="8" cy="19.5" r="2.2" className="fill-white" />
      <path
        d="M8 19.5c0-5 5-2.5 7-6.5 1-2 1.2-3 3-3"
        className="route-draw stroke-white"
        strokeWidth="1.8"
        strokeLinecap="round"
        pathLength="100"
      />
      <circle cx="19.5" cy="9.5" r="2.2" className="fill-sky-200" />
    </svg>
  );
}

export function Page({ children, wide = false, roomy = false }) {
  const width = wide ? "max-w-7xl" : roomy ? "max-w-5xl" : "max-w-3xl";
  return (
    <div className="app-bg min-h-screen">
      <header className="sticky top-0 z-30 border-b border-slate-200/80 bg-white/90 backdrop-blur supports-[backdrop-filter]:bg-white/75">
        <div className={`mx-auto flex items-center justify-between gap-3 px-4 py-2.5 ${width}`}>
          <Link
            to="/"
            className="flex items-center gap-2 rounded-md font-display text-lg font-semibold tracking-tight text-slate-900"
          >
            <Mark />
            Waypoint
          </Link>
          <nav aria-label="Main" className="flex items-center gap-1">
            {[
              ["/", "Plan a trip"],
              ["/groups/new", "Plan a group trip"],
            ].map(([to, label]) => (
              <NavLink
                key={to}
                to={to}
                end
                className={({ isActive }) =>
                  `inline-flex min-h-11 items-center rounded-lg px-2.5 text-sm font-medium transition-colors sm:px-3 ${
                    isActive ? "bg-sky-50 text-sky-800" : "text-slate-600 hover:bg-slate-100 hover:text-sky-800"
                  }`
                }
              >
                {label}
              </NavLink>
            ))}
          </nav>
        </div>
      </header>
      <main className={`mx-auto px-4 py-8 sm:py-10 ${width}`}>{children}</main>
    </div>
  );
}
