import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ApiError,
  closeVotes,
  rememberGroupForTrip,
  planGroup,
  rotateInvite,
  saveProfile,
  voteOnBallot,
} from "../api";
import Ballots from "../components/group/Ballots";
import FairnessPanel from "../components/group/FairnessPanel";
import ProfileForm from "../components/group/ProfileForm";
import {
  Badge,
  Card,
  EmptyState,
  ErrorState,
  LoadingPage,
  Page,
  PrimaryButton,
  SecondaryButton,
  Spinner,
} from "../components/ui";
import { rememberedToken, useGroup } from "../hooks/useGroup";
import { formatRupees, usdToInr } from "../lib/currency";
import { formatDay } from "../lib/format";

const STATUS = {
  collecting: ["slate", "Collecting preferences"],
  planning: ["amber", "Planning…"],
  planned: ["green", "Planned"],
  failed: ["red", "Planning failed"],
};

const message = (err) => (err instanceof ApiError ? err.message : "Something went wrong. Try again.");

function Invite({ token, onNew }) {
  const [copied, setCopied] = useState(false);
  const link = `${window.location.origin}/join/${token}`;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // clipboard blocked: the link is in the box to copy by hand
    }
  };
  return (
    <Card title="Invite people">
      <p className="text-sm text-slate-600">
        Anyone with this link can join and add their preferences. No account needed.
      </p>
      <div className="mt-3 flex gap-2">
        <input
          readOnly
          aria-label="Invite link"
          value={link}
          onFocus={(e) => e.target.select()}
          className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-sm"
        />
        <SecondaryButton onClick={copy}>{copied ? "Copied" : "Copy"}</SecondaryButton>
      </div>
      <button type="button" onClick={onNew} className="mt-2 text-xs text-slate-500 underline">
        Make a new link (the old one stops working)
      </button>
    </Card>
  );
}

function Merged({ merged }) {
  if (!merged) return null;
  const interests = Object.entries(merged.interest_weights);
  return (
    <Card title="What the group wants so far">
      <dl className="space-y-2 text-sm text-slate-700">
        <div>
          <dt className="inline font-medium text-slate-900">Budget: </dt>
          <dd className="inline">
            {merged.budget_per_person
              ? `${formatRupees(usdToInr(merged.budget_per_person))} per person (the lowest highest budget)`
              : "nobody gave one"}
          </dd>
        </div>
        <div>
          <dt className="inline font-medium text-slate-900">Interests: </dt>
          <dd className="inline">
            {interests.length ? interests.map(([name, w]) => `${name} (${w})`).join(", ") : "none yet"}
          </dd>
        </div>
        <div>
          <dt className="inline font-medium text-slate-900">Must-dos: </dt>
          <dd className="inline">
            {merged.must_dos.length
              ? merged.must_dos
                  .map((m) => {
                    const who = m.members
                      .map((id) => merged.members.find((x) => x.id === id)?.name)
                      .filter(Boolean)
                      .join(" & ");
                    return `${m.name} (${who})`;
                  })
                  .join(", ")
              : "none"}
          </dd>
        </div>
        <div>
          <dt className="inline font-medium text-slate-900">Dealbreakers (nobody gets these): </dt>
          <dd className="inline">{merged.dealbreakers.join(", ") || "none"}</dd>
        </div>
      </dl>
    </Card>
  );
}

export default function Group() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const token = rememberedToken(id, params.get("t"));
  const { group, error, loading, feed, live, apply, reload } = useGroup(id, token);
  const [actionError, setActionError] = useState(null);
  const [busy, setBusy] = useState(null);

  if (!token) {
    return (
      <Page>
        <EmptyState
          title="This link is missing its key"
          message="Open the invite link you were sent, or the link you got when you created the group."
        />
      </Page>
    );
  }
  if (loading) return <LoadingPage label="Loading the group…" />;
  if (error || !group) {
    return (
      <Page>
        <ErrorState
          title="Could not open the group"
          message={error?.status === 403 ? "This link does not work for this group." : (error?.message ?? "")}
          action={<SecondaryButton onClick={reload}>Try again</SecondaryButton>}
        />
      </Page>
    );
  }

  const organiser = group.you.role === "organiser";
  const submitted = group.members.filter((m) => m.submitted).length;
  const [tone, statusText] = STATUS[group.status] ?? STATUS.collecting;

  const run = async (name, work) => {
    setBusy(name);
    setActionError(null);
    try {
      return await work();
    } catch (err) {
      setActionError(message(err));
      return null;
    } finally {
      setBusy(null);
    }
  };

  const onSave = async (profile) => {
    const next = await run("save", () => saveProfile(id, token, profile));
    if (next) apply(next);
    return next ? null : "Could not save. Try again.";
  };
  const onVote = async (ballotId, placeId) => {
    const next = await run("vote", () => voteOnBallot(id, token, ballotId, placeId));
    if (next) apply(next);
  };
  const onClose = async () => {
    const next = await run("close", () => closeVotes(id, token));
    if (next) apply(next);
  };
  const onPlan = async () => {
    await run("plan", () => planGroup(id, token));
    reload();
  };
  const onNewInvite = async () => {
    await run("invite", () => rotateInvite(id, token));
    reload();
  };

  return (
    <Page>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-3xl font-semibold tracking-tight text-slate-900">
          Group trip to {group.destination}
        </h1>
        <Badge tone={tone}>{statusText}</Badge>
      </div>
      <p className="mt-1 text-slate-600">
        {formatDay(group.start_date)} to {formatDay(group.end_date)} · you are {group.you.name}
        {organiser ? " (organiser)" : ""}
      </p>

      {actionError && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">
          {actionError}
        </p>
      )}
      {group.error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">
          {group.error}
        </p>
      )}

      <div className="mt-6 grid gap-6 lg:grid-cols-2 lg:items-start">
        <div className="space-y-6">
        <Card
          title="Who is in"
          aside={
            <span className="text-xs text-slate-500">{live ? "● live" : "connecting…"}</span>
          }
        >
          <ul className="divide-y divide-slate-100" aria-label="Members">
            {group.members.map((m) => (
              <li key={m.id} className="flex items-center justify-between py-2 text-sm">
                <span className="text-slate-800">
                  {m.name}
                  {m.you ? " (you)" : ""}
                  {m.role === "organiser" ? " · organiser" : ""}
                </span>
                <Badge tone={m.submitted ? "green" : "slate"}>
                  {m.submitted ? "preferences in" : "waiting"}
                </Badge>
              </li>
            ))}
          </ul>
          {feed.length > 0 && (
            <ul aria-live="polite" aria-label="Recent activity" className="mt-3 space-y-1 border-t border-slate-100 pt-3 text-xs text-slate-500">
              {feed.map((e) => (
                <li key={e.seq}>{e.message}</li>
              ))}
            </ul>
          )}
        </Card>

        {organiser && group.invite_token && <Invite token={group.invite_token} onNew={onNewInvite} />}
        </div>

        <div className="space-y-6">
        <ProfileForm
          key={group.your_profile ? "saved" : "new"}
          initial={group.your_profile}
          saved={Boolean(group.your_profile)}
          onSave={onSave}
        />

        <Merged merged={group.merged} />
        </div>

        {organiser && (
          <Card title="Plan the trip" className="lg:col-span-2">
            <p className="text-sm text-slate-600">
              {submitted} of {group.members.length} have sent their preferences. Planning uses
              whatever is in; anyone still missing is left out of this plan.
            </p>
            <PrimaryButton
              className="mt-3"
              onClick={onPlan}
              disabled={submitted === 0 || group.status === "planning" || busy === "plan"}
            >
              {group.status === "planned" || group.status === "failed"
                ? "Plan again (this resets the votes)"
                : `Plan the trip for ${submitted} ${submitted === 1 ? "person" : "people"}`}
            </PrimaryButton>
          </Card>
        )}

        {group.status === "planning" && (
          <p role="status" className="flex items-center gap-2 text-sm text-slate-600 lg:col-span-2">
            <Spinner /> Planning the trip for the group…
          </p>
        )}

        {group.trip_id && group.status === "planned" && (
          <div className="space-y-6 lg:col-span-2">
            <Card title="The plan">
              <Link
                to={`/trips/${group.trip_id}`}
                onClick={() => rememberGroupForTrip(group.trip_id, token)}
                className="inline-flex rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-700"
              >
                Open the itinerary
              </Link>
            </Card>
            <FairnessPanel rows={group.fairness} />
            <Ballots
              ballots={group.ballots}
              members={group.members}
              you={group.you}
              isOrganiser={organiser}
              onVote={onVote}
              onClose={onClose}
              closing={busy === "close"}
            />
          </div>
        )}
      </div>
    </Page>
  );
}
