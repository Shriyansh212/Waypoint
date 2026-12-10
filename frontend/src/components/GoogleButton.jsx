import { useEffect, useRef, useState } from "react";

const SCRIPT = "https://accounts.google.com/gsi/client";

function loadScript() {
  if (window.google?.accounts?.id) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${SCRIPT}"]`);
    const script = existing ?? Object.assign(document.createElement("script"), { src: SCRIPT, async: true });
    script.addEventListener("load", resolve, { once: true });
    script.addEventListener("error", reject, { once: true });
    if (!existing) document.head.appendChild(script);
  });
}

/**
 * Google's own sign-in button. Google hands back a signed ID token (`credential`); the page
 * passes it to the server, which verifies it and starts the session. Nothing else from Google
 * is kept in the page.
 */
export default function GoogleButton({ clientId, onCredential, onError }) {
  const box = useRef(null);
  const [failed, setFailed] = useState(false);
  const latest = useRef({ onCredential, onError });
  useEffect(() => {
    latest.current = { onCredential, onError };
  });

  useEffect(() => {
    let live = true;
    loadScript()
      .then(() => {
        if (!live || !box.current) return;
        window.google.accounts.id.initialize({
          client_id: clientId,
          callback: (response) => latest.current.onCredential(response.credential),
        });
        window.google.accounts.id.renderButton(box.current, {
          theme: "outline",
          size: "medium",
          text: "signin_with",
        });
      })
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, [clientId]);

  if (failed) return <span className="text-xs text-slate-500">Google sign-in is unavailable</span>;
  return <div ref={box} aria-label="Sign in with Google" />;
}
