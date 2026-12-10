import { useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../hooks/useAuth";
import GoogleButton from "./GoogleButton";

export function quotaText(quota) {
  if (!quota) return null;
  if (quota.remaining === 0) return "No plans left today";
  return `${quota.remaining} of ${quota.limit} plans left today`;
}

/** The header's right-hand side: sign in, or who you are, My trips, and the daily allowance. */
export default function AccountMenu() {
  const { me, clientId, signIn, signOut } = useAuth();
  const [error, setError] = useState(null);
  if (me === null) return null;
  const left = quotaText(me.quota);

  return (
    <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-1 text-sm">
      {left && (
        <span
          data-testid="quota"
          className={me.quota.remaining === 0 ? "text-red-700" : "text-slate-500"}
        >
          {left}
        </span>
      )}
      {me.user ? (
        <>
          <Link to="/my-trips" className="text-sky-700 hover:underline">
            My trips
          </Link>
          <span className="text-slate-600" title={me.user.email}>
            {me.user.name ?? me.user.email}
          </span>
          <button
            type="button"
            onClick={() => signOut().catch((err) => setError(err.message))}
            className="text-slate-500 hover:underline"
          >
            Sign out
          </button>
        </>
      ) : (
        clientId && (
          <GoogleButton
            clientId={clientId}
            onCredential={(credential) => signIn(credential).catch((err) => setError(err.message))}
          />
        )
      )}
      {error && (
        <span role="alert" className="text-red-700">
          {error}
        </span>
      )}
    </div>
  );
}
