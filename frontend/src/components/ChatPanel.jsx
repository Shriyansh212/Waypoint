import { useEffect, useRef, useState } from "react";
import { ApiError, streamChat } from "../api";
import { safeUrl } from "../lib/safe";
import ChatText from "./ChatText";
import { PrimaryButton, SecondaryButton, Spinner } from "./ui";

const SUGGESTIONS = [
  "What is the first stop on day 1?",
  "Which opening hours are unverified?",
  "How do I get around the city?",
  "What will the weather be like?",
];
const EDIT_SUGGESTIONS = ["Make day 2 lighter", "Add a beach afternoon"];
const HISTORY_TURNS = 6; // how much of the conversation is sent back with each question

let nextId = 1;
const newId = () => nextId++;

// What the traveller reads when asking fails, and what to do about it. The backend's own message
// (rate limit, model not set up, ...) is kept when it is specific; the rest get a next step.
export function chatErrorMessage(err) {
  if (err instanceof ApiError) {
    if (err.status === 0) return err.message; // cannot reach the server / wrong API address
    if (err.status === 429) return `${err.message} You can keep using the plan meanwhile.`;
    if (err.status === 409 || err.status === 404) return err.message;
    if (err.status >= 500)
      return `The assistant's server returned an error (${err.status}). It may be starting up or busy: wait a few seconds, then press Try again.`;
    return err.message;
  }
  if (err instanceof TypeError || err?.name === "TypeError")
    return "The connection dropped before the answer finished. Check your connection, then press Try again.";
  return "The assistant ran into a problem reading the answer. Press Try again.";
}

function Sources({ sources, attribution, attributionUrl }) {
  if (!sources?.length && !attribution) return null;
  return (
    <div className="mt-2 border-t border-slate-200 pt-2 text-xs text-slate-500">
      {sources?.length > 0 && (
        <p>
          Guide sections used:{" "}
          {sources.map((s, i) => (
            <span key={s.id}>
              {i > 0 && ", "}
              {safeUrl(s.url) ? (
                <a href={safeUrl(s.url)} target="_blank" rel="noopener noreferrer" className="text-sky-700 underline">
                  {s.title}
                </a>
              ) : (
                s.title
              )}
            </span>
          ))}
        </p>
      )}
      {attribution && (
        <p>
          {safeUrl(attributionUrl) ? (
            <a href={safeUrl(attributionUrl)} target="_blank" rel="noopener noreferrer" className="underline">
              {attribution}
            </a>
          ) : (
            attribution
          )}
        </p>
      )}
    </div>
  );
}

/** A change the assistant checked and proposes. It is only a proposal: nothing happens until the
 *  traveller presses Apply, which sends these same operations to PATCH /items. */
function Proposal({ m, onApply, onDecline }) {
  const { proposal, proposalState: state } = m;
  const { preview } = proposal;
  return (
    <div className="mt-3 rounded-lg border border-sky-200 bg-sky-50 p-3" aria-label="Proposed change">
      <p className="text-xs font-semibold uppercase tracking-wide text-sky-800">Proposed change</p>
      <ul className="mt-1 list-disc break-words pl-5 text-slate-800">
        {proposal.lines.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      {preview.changes.length > 0 && (
        <ul className="mt-2 space-y-1 break-words text-xs text-slate-600">
          {preview.changes.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </ul>
      )}
      <p className="mt-2 text-xs text-slate-600">
        Checks after the change: {preview.checks_passed} of {preview.checks_total} pass.
      </p>
      {preview.warnings.map((w) => (
        <p key={w} className="text-xs text-amber-800">
          {w}
        </p>
      ))}
      {state === "pending" || state === "applying" ? (
        <div className="mt-3 flex gap-2">
          <PrimaryButton className="!py-1.5" disabled={state === "applying"} onClick={onApply}>
            {state === "applying" ? "Applying…" : "Apply this change"}
          </PrimaryButton>
          <SecondaryButton className="!py-1.5" disabled={state === "applying"} onClick={onDecline}>
            No thanks
          </SecondaryButton>
        </div>
      ) : (
        <p className="mt-3 text-xs font-medium text-slate-600">
          {{ applied: "Applied.", declined: "Not applied.", failed: "Could not be applied." }[state]}
        </p>
      )}
    </div>
  );
}

function Message({ m, onRetry, onApply, onDecline, onAlternative }) {
  if (m.role === "user") {
    return (
      <div className="ml-8 self-end rounded-2xl rounded-br-sm bg-sky-600 px-3 py-2 text-sm text-white">
        <p className="whitespace-pre-wrap break-words">{m.text}</p>
      </div>
    );
  }
  const waiting = m.status === "streaming" && !m.text;
  return (
    <div className="mr-8 self-start rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-4 py-3 text-sm text-slate-800">
      {waiting && (
        <p className="flex items-center gap-2 text-slate-500">
          <Spinner className="size-4" />
          {m.tool ?? "Thinking"}…
        </p>
      )}
      {/* Paragraphs, lists and bold only, built as React elements: never interpreted as HTML. */}
      {m.text && <ChatText text={m.text} />}
      {m.status === "streaming" && m.text && <span className="ml-0.5 inline-block h-3 w-1 animate-pulse bg-slate-400" />}
      {m.status === "error" && (
        <div role="alert" className="mt-1 text-red-700">
          <p>{m.error}</p>
          <button type="button" onClick={onRetry} className="mt-1 underline">
            Try again
          </button>
        </div>
      )}
      {m.status === "done" && m.proposal && <Proposal m={m} onApply={onApply} onDecline={onDecline} />}
      {m.alternatives?.length > 0 && (
        <div className="mt-2 space-y-2">
          {m.alternatives.map((a) => (
            <div key={a.message} className="flex flex-wrap items-center gap-2">
              <span className="min-w-0 break-words">{a.message}</span>
              <SecondaryButton className="!py-1" onClick={() => onAlternative(a)}>
                Apply this fix and my change
              </SecondaryButton>
            </div>
          ))}
        </div>
      )}
      {m.status === "done" && (
        <Sources sources={m.sources} attribution={m.attribution} attributionUrl={m.attributionUrl} />
      )}
    </div>
  );
}

/** Side panel to ask about the plan, the city and the weather. Answers stream in. */
export default function ChatPanel({ tripId, onClose, onApply }) {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const abort = useRef(null);
  const input = useRef(null);
  const log = useRef(null);

  useEffect(() => {
    input.current?.focus();
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      abort.current?.abort();
    };
  }, [onClose]);

  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [messages]);

  const patch = (id, change) =>
    setMessages((all) => all.map((m) => (m.id === id ? { ...m, ...(typeof change === "function" ? change(m) : change) } : m)));

  const say = (text, extra = {}) =>
    setMessages((all) => [...all, { id: newId(), role: "assistant", text, status: "done", ...extra }]);

  /** Send a proposal's operations (or an alternative's) through the same PATCH as any edit, then
   *  say what changed and what the checks now say. */
  const applyOps = async (m, operations, lines = m.proposal.lines) => {
    patch(m.id, { proposalState: "applying" });
    const outcome = await onApply(operations);
    if (outcome.ok) {
      patch(m.id, { proposalState: "applied" });
      const { checks } = outcome.trip.result;
      const problems = checks.items.filter((c) => c.severity === "error").map((c) => c.message);
      say(
        `Done: ${lines.join("; ")}. I re-checked the plan: ${checks.passed} of ${checks.total} checks pass` +
          (problems.length ? `, but there are problems: ${problems.join(" ")}` : ".") +
          " You can undo this with “Undo last change”.",
      );
    } else if (outcome.rejection) {
      patch(m.id, { proposalState: "failed" });
      const why = outcome.rejection.problems.map((p) => p.message).join(" ") || outcome.rejection.detail;
      say(`That no longer fits, so nothing was changed. ${why}`, {
        alternatives: outcome.rejection.suggestions.map((s) => ({
          message: s.message,
          operations: [s.operation, ...operations],
          source: m,
        })),
      });
    } else {
      patch(m.id, { proposalState: "pending" });
      say(`I could not apply that: ${outcome.error}`);
    }
  };

  const ask = async (text, base = messages) => {
    const question = text.trim();
    if (!question || busy) return;
    const history = base
      .filter((m) => m.status !== "error" && m.text)
      .slice(-HISTORY_TURNS)
      .map((m) => ({ role: m.role, text: m.text }));
    const answerId = newId();
    setMessages([
      ...base,
      { id: newId(), role: "user", text: question, status: "done" },
      { id: answerId, role: "assistant", text: "", status: "streaming", question, history },
    ]);
    setDraft("");
    setBusy(true);
    const controller = new AbortController();
    abort.current = controller;
    try {
      await streamChat(
        tripId,
        question,
        history,
        (name, data) => {
          if (name === "tool") patch(answerId, { tool: data.label });
          else if (name === "delta") patch(answerId, (m) => ({ text: m.text + data.text }));
          else if (name === "sources")
            patch(answerId, {
              sources: data.sources,
              attribution: data.attribution,
              attributionUrl: data.attribution_url,
            });
          else if (name === "proposal") patch(answerId, { proposal: data, proposalState: "pending" });
          else if (name === "done") patch(answerId, { status: "done" });
          else if (name === "error") patch(answerId, { status: "error", error: data.message });
        },
        controller.signal,
      );
      patch(answerId, (m) =>
        m.status === "streaming"
          ? { status: "error", error: "The answer was cut off before it finished. Press Try again." }
          : {},
      );
    } catch (err) {
      if (err.name !== "AbortError") {
        patch(answerId, {
          status: "error",
          error: chatErrorMessage(err),
        });
      }
    } finally {
      setBusy(false);
    }
  };

  const retry = (m) => {
    // Drop the failed answer and its question, then ask again.
    const idx = messages.findIndex((x) => x.id === m.id);
    ask(m.question, messages.slice(0, idx - 1));
  };

  return (
    <aside
      role="dialog"
      aria-label="Ask about this trip"
      className="fixed inset-y-0 right-0 z-[1200] flex w-full flex-col border-l border-slate-200 bg-slate-50 shadow-2xl sm:w-[26rem]"
    >
      <header className="flex items-center justify-between border-b border-slate-200 bg-white px-4 py-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">Ask about this trip</h2>
          <p className="text-xs text-slate-500">
            Answers come from your plan, Wikivoyage and the weather. I can suggest changes, but
            nothing changes until you press Apply.
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close chat"
          className="grid size-8 place-items-center rounded-full text-xl text-slate-500 hover:bg-slate-100"
        >
          ×
        </button>
      </header>

      <div ref={log} role="log" aria-live="polite" className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
        {messages.length === 0 ? (
          <div>
            <p className="text-sm text-slate-600">Try asking:</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {[...SUGGESTIONS, ...(onApply ? EDIT_SUGGESTIONS : [])].map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => ask(s)}
                  className="rounded-full border border-slate-300 bg-white px-3 py-1.5 text-left text-sm text-slate-700 hover:bg-slate-50"
                >
                  {s}
                </button>
              ))}
            </div>
            <p className="mt-4 text-xs text-slate-500">
              I cannot tell you about prices, visas or closures: our sources do not cover them.
            </p>
          </div>
        ) : (
          messages.map((m) => (
            <Message
              key={m.id}
              m={m}
              onRetry={() => retry(m)}
              onApply={() => applyOps(m, m.proposal.operations)}
              onDecline={() => {
                patch(m.id, { proposalState: "declined" });
                say("Okay, I left your plan as it was.");
              }}
              onAlternative={(a) => applyOps(a.source, a.operations, [a.message, ...a.source.proposal.lines])}
            />
          ))
        )}
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          ask(draft);
        }}
        className="flex gap-2 border-t border-slate-200 bg-white p-3"
      >
        <input
          ref={input}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          maxLength={500}
          aria-label="Your question"
          placeholder="Ask a question…"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-200"
        />
        {busy ? (
          <SecondaryButton type="button" onClick={() => abort.current?.abort()}>
            Stop
          </SecondaryButton>
        ) : (
          <PrimaryButton type="submit" disabled={!draft.trim()}>
            Send
          </PrimaryButton>
        )}
      </form>
    </aside>
  );
}
