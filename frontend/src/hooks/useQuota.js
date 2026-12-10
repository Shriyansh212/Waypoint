import { useCallback, useEffect, useState } from "react";
import { getQuota } from "../api";

export function quotaText(quota) {
  if (!quota) return null;
  if (quota.remaining === 0) return "No plans left today";
  return `${quota.remaining} of ${quota.limit} plans left today`;
}

/** This browser's daily allowance: { quota | null, refresh() }. A failed read just hides it. */
export function useQuota() {
  const [quota, setQuota] = useState(null);
  const refresh = useCallback(async () => {
    try {
      setQuota(await getQuota());
    } catch {
      /* the allowance is a nicety; the server still enforces it */
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    getQuota(controller.signal)
      .then(setQuota)
      .catch(() => {});
    return () => controller.abort();
  }, []);
  return { quota, refresh };
}
