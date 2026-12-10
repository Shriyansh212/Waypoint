import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { getAuthConfig, getMe, signInWithGoogle, signOut as apiSignOut } from "../api";

const AuthContext = createContext(null);

/**
 * Who is signed in, and today's generation allowance. The session is an httpOnly cookie the page
 * never sees; this just asks the server (GET /api/me) and keeps the answer.
 *
 *   me         { user: {id,email,name} | null, quota: {limit,used,remaining,resets_at} | null }
 *              or null until the first answer
 *   clientId   Google's OAuth client id for the button; null when sign-in is off on this server
 *   refresh()  read /api/me again (after planning a trip, the allowance changes)
 *   signIn(credential), signOut()
 */
export function AuthProvider({ children }) {
  const [me, setMe] = useState(null);
  const [clientId, setClientId] = useState(null);

  const refresh = useCallback(async () => {
    try {
      setMe(await getMe());
    } catch {
      // the server is unreachable or waking up: keep what we know
    }
  }, []);

  useEffect(() => {
    let live = true;
    getMe()
      .then((next) => live && setMe(next))
      .catch(() => {});
    getAuthConfig()
      .then((config) => live && setClientId(config.google_client_id))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  const signIn = useCallback(async (credential) => setMe(await signInWithGoogle(credential)), []);
  const signOut = useCallback(async () => {
    await apiSignOut();
    await refresh();
  }, [refresh]);

  const value = useMemo(
    () => ({ me, clientId, refresh, signIn, signOut }),
    [me, clientId, refresh, signIn, signOut],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
