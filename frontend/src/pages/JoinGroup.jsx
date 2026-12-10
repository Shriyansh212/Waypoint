import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError, joinGroup } from "../api";
import { Card, Page, PrimaryButton } from "../components/ui";
import { rememberedToken } from "../hooks/useGroup";

/** What an invite link opens: a name, and you are in. The invite carries a signed token. */
export default function JoinGroup() {
  const { token } = useParams();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const submit = async (event) => {
    event.preventDefault();
    if (!name.trim()) return setError("Please tell the group your name.");
    setBusy(true);
    setError(null);
    try {
      const joined = await joinGroup(token, name.trim());
      rememberedToken(joined.group_id, joined.member_token);
      navigate(`/groups/${joined.group_id}?t=${encodeURIComponent(joined.member_token)}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setBusy(false);
    }
  };

  return (
    <Page>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-900">Join the trip</h1>
      <p className="mt-2 text-slate-600">
        You have been invited to plan a trip together. Add your name, then say what you would like.
        No account needed.
      </p>
      <form onSubmit={submit} noValidate className="mt-8" aria-label="Join the group">
        <Card>
          <label className="block text-sm font-medium text-slate-800">
            Your name
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
            />
          </label>
          {error && (
            <p role="alert" className="mt-3 text-sm text-red-700">
              {error}
            </p>
          )}
          <PrimaryButton type="submit" disabled={busy} className="mt-4">
            {busy ? "Joining…" : "Join"}
          </PrimaryButton>
        </Card>
      </form>
    </Page>
  );
}
