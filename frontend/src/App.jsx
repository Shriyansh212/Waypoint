import { useEffect, useState } from "react";

const STATES = {
  loading: { text: "Checking API…", tone: "text-slate-500" },
  healthy: { text: "API healthy, DB connected", tone: "text-emerald-600" },
  dbDown: { text: "API healthy, DB unavailable", tone: "text-amber-600" },
  apiDown: { text: "API unreachable", tone: "text-red-600" },
};

async function checkHealth() {
  try {
    const res = await fetch("/health");
    const body = await res.json();
    return res.ok && body.db === "connected" ? "healthy" : "dbDown";
  } catch {
    return "apiDown";
  }
}

export default function App() {
  const [state, setState] = useState("loading");

  useEffect(() => {
    checkHealth().then(setState);
  }, []);

  const { text, tone } = STATES[state];

  return (
    <main className="min-h-screen grid place-items-center bg-slate-50">
      <div className="text-center">
        <h1 className="text-3xl font-semibold text-slate-900">Waypoint</h1>
        <p className={`mt-3 text-lg ${tone}`}>{text}</p>
      </div>
    </main>
  );
}
