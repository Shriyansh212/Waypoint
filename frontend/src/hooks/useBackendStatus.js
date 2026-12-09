import { useCallback, useEffect, useState } from "react";
import { waitForBackend } from "../api";

/**
 * Is the API awake? "checking" (first ping in flight) -> "ready", or "waking" if the first
 * ping failed and we are still polling, or "down" if it never answered. Mounting the landing
 * page is what sends the first ping, so a sleeping Render instance starts waking as soon as a
 * visitor arrives, not when they press the button.
 */
export function useBackendStatus() {
  const [status, setStatus] = useState("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    waitForBackend({
      signal: controller.signal,
      onFirstFailure: () => setStatus("waking"),
    }).then((ok) => {
      if (!controller.signal.aborted) setStatus(ok ? "ready" : "down");
    });
    return () => controller.abort();
  }, [attempt]);

  const retry = useCallback(() => {
    setStatus("checking");
    setAttempt((n) => n + 1);
  }, []);
  return { status, retry };
}
