import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getMyTrips } from "../api";
import GoogleButton from "../components/GoogleButton";
import {
  Badge,
  Card,
  EmptyState,
  ErrorState,
  LoadingPage,
  Page,
  PrimaryButton,
  SecondaryLink,
} from "../components/ui";
import { useAuth } from "../hooks/useAuth";
import { formatDay } from "../lib/format";

const STATUS = {
  complete: ["green", "Ready"],
  needs_user_input: ["amber", "Needs attention"],
  running: ["slate", "Planning…"],
  failed: ["red", "Failed"],
};

function Trips() {
  const [state, setState] = useState({ phase: "loading", trips: [], error: null });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    getMyTrips(controller.signal)
      .then((trips) => setState({ phase: "ready", trips, error: null }))
      .catch((error) => {
        if (error.name !== "AbortError") setState({ phase: "error", trips: [], error });
      });
    return () => controller.abort();
  }, [attempt]);

  const retry = () => {
    setState({ phase: "loading", trips: [], error: null });
    setAttempt((n) => n + 1);
  };

  if (state.phase === "loading") return <LoadingPage label="Loading your trips…" />;
  if (state.phase === "error") {
    return (
      <ErrorState
        title="Could not load your trips"
        message={state.error.message}
        action={<PrimaryButton onClick={retry}>Try again</PrimaryButton>}
      />
    );
  }
  if (!state.trips.length) {
    return (
      <EmptyState
        title="No trips yet"
        message="Trips you plan while signed in, or planned in this browser before you signed in, show up here."
        action={<SecondaryLink to="/">Plan a trip</SecondaryLink>}
      />
    );
  }
  return (
    <ul className="space-y-3" aria-label="Your trips">
      {state.trips.map((trip) => {
        const [tone, label] = STATUS[trip.status] ?? STATUS.complete;
        return (
          <li key={trip.id}>
            <Link
              to={trip.status === "running" ? `/trips/${trip.id}/generating` : `/trips/${trip.id}`}
              className="block rounded-2xl border border-slate-200 bg-white p-4 shadow-sm hover:border-sky-300"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-medium text-slate-900">{trip.destination ?? "Trip"}</span>
                <span className="flex gap-2">
                  {trip.group_id && <Badge tone="sky">Group</Badge>}
                  <Badge tone={tone}>{label}</Badge>
                </span>
              </div>
              {trip.start_date && (
                <p className="mt-1 text-sm text-slate-600">
                  {formatDay(trip.start_date)} to {formatDay(trip.end_date)}
                </p>
              )}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Everything the signed-in user owns, newest first. */
export default function MyTrips() {
  const { me, clientId, signIn } = useAuth();
  const [error, setError] = useState(null);
  return (
    <Page>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-900">My trips</h1>
      <div className="mt-6">
        {me === null ? (
          <LoadingPage label="Checking who you are…" />
        ) : me.user ? (
          <Trips />
        ) : (
          <Card title="Sign in to see your trips">
            <p className="text-sm text-slate-600">
              Trips you planned in this browser before signing in are added to your account when you
              sign in.
            </p>
            {clientId ? (
              <div className="mt-4">
                <GoogleButton
                  clientId={clientId}
                  onCredential={(credential) =>
                    signIn(credential).catch((err) => setError(err.message))
                  }
                />
              </div>
            ) : (
              <p className="mt-3 text-sm text-slate-500">Sign-in is not set up on this server.</p>
            )}
            {error && (
              <p role="alert" className="mt-3 text-sm text-red-700">
                {error}
              </p>
            )}
          </Card>
        )}
      </div>
    </Page>
  );
}
