import { useState } from "react";
import { Badge, Card, SecondaryButton } from "../ui";

const names = (ids, members) =>
  ids.map((id) => members.find((m) => m.id === id)?.name).filter(Boolean).join(", ");

const STATUS = {
  open: ["slate", "Open"],
  closed: ["amber", "Applying…"],
  applied: ["green", "Applied"],
  failed: ["red", "Could not be fitted in"],
};

function Ballot({ ballot, members, you, onVote }) {
  const [pending, setPending] = useState(null); // the choice just made, shown at once
  const mine = pending ?? ballot.votes?.[you.id];
  const open = ballot.status === "open";
  const [tone, statusText] = STATUS[ballot.status] ?? STATUS.open;
  const winner = ballot.options.find((o) => o.place_id === ballot.winner);

  const vote = async (placeId) => {
    setPending(placeId);
    await onVote(ballot.id, placeId);
    setPending(null);
  };

  return (
    <li className="rounded-lg border border-slate-200 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-medium text-slate-900">
          Day {ballot.day}, stop {ballot.position} · around {ballot.start}
        </p>
        <Badge tone={tone}>{statusText}</Badge>
      </div>
      <fieldset className="mt-2 space-y-2" disabled={!open || pending !== null}>
        <legend className="sr-only">Options for day {ballot.day}, stop {ballot.position}</legend>
        {ballot.options.map((option) => {
          const checked = (mine ?? null) === option.place_id;
          return (
            <label
              key={option.place_id}
              className={`flex cursor-pointer items-start gap-3 rounded-lg border p-2 text-sm ${
                checked ? "border-sky-500 bg-sky-50" : "border-slate-200"
              } ${ballot.winner === option.place_id ? "ring-2 ring-emerald-400" : ""}`}
            >
              <input
                type="radio"
                name={`ballot-${ballot.id}`}
                checked={checked}
                onChange={() => vote(option.place_id)}
                className="mt-1"
              />
              <span>
                <span className="font-medium text-slate-900">{option.name}</span>
                {option.current && <span className="ml-2 text-xs text-slate-500">in the plan now</span>}
                {option.serves.length > 0 && (
                  <span className="block text-xs text-slate-500">
                    Suits {names(option.serves, members)}
                  </span>
                )}
              </span>
            </label>
          );
        })}
      </fieldset>
      <p className="mt-2 text-xs text-slate-500">
        {open
          ? `${ballot.voted?.length ?? 0} of ${members.filter((m) => m.submitted).length} have voted${
              mine ? " · you can change your vote" : ""
            }`
          : winner
            ? `${winner.name} won`
            : ""}
        {ballot.note ? ` · ${ballot.note}` : ""}
      </p>
    </li>
  );
}

/** Contested stops: each has the stop that is in the plan and one or two alternatives. */
export default function Ballots({ ballots, members, you, isOrganiser, onVote, onClose, closing }) {
  if (!ballots?.length) return null;
  const open = ballots.some((b) => b.status === "open");
  return (
    <Card title="Vote on the contested stops">
      <p className="mb-3 text-sm text-slate-600">
        These stops favour some of you over others. Pick the one you would like. When everyone has
        voted, the winners are put in the plan and the day is checked again.
      </p>
      <ul className="space-y-3" aria-label="Ballots">
        {ballots.map((ballot) => (
          <Ballot key={ballot.id} ballot={ballot} members={members} you={you} onVote={onVote} />
        ))}
      </ul>
      {isOrganiser && open && (
        <SecondaryButton className="mt-3" onClick={onClose} disabled={closing}>
          {closing ? "Applying…" : "Close voting now and apply the winners"}
        </SecondaryButton>
      )}
    </Card>
  );
}
