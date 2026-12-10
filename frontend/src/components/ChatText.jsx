import { Fragment } from "react";

// The assistant writes a small, safe subset: paragraphs, "- " or "1." lists and **bold**. It is
// turned into React elements here, never into HTML, so nothing the model (or the guide text it
// read) writes can inject markup, links or scripts. Anything else is shown as plain text.

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

function Inline({ text }) {
  const parts = text.split(/(\*\*[^*\n]+\*\*)/g);
  return parts.map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? (
      <strong key={i} className="font-semibold text-slate-900">
        {part.slice(2, -2)}
      </strong>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}

/** Split an answer into blocks: { type: "p" | "ul" | "ol", lines: string[] }. */
export function parseChatText(text) {
  const blocks = [];
  for (const chunk of text.replace(/\r\n/g, "\n").split(/\n{2,}/)) {
    const lines = chunk.split("\n").filter((l) => l.trim() !== "");
    if (lines.length === 0) continue;
    // A paragraph can introduce a list on the next line ("Try these:\n- a\n- b").
    let start = 0;
    while (start < lines.length && !BULLET.test(lines[start]) && !NUMBERED.test(lines[start])) start++;
    if (start > 0) blocks.push({ type: "p", lines: lines.slice(0, start) });
    const rest = lines.slice(start);
    let i = 0;
    while (i < rest.length) {
      const bullet = BULLET.test(rest[i]);
      const numbered = !bullet && NUMBERED.test(rest[i]);
      if (!bullet && !numbered) {
        blocks.push({ type: "p", lines: [rest[i]] });
        i++;
        continue;
      }
      const matcher = bullet ? BULLET : NUMBERED;
      const items = [];
      while (i < rest.length && matcher.test(rest[i])) {
        items.push(rest[i].match(matcher)[1]);
        i++;
      }
      blocks.push({ type: bullet ? "ul" : "ol", lines: items });
    }
  }
  return blocks;
}

export default function ChatText({ text }) {
  return (
    <div className="space-y-2 break-words leading-relaxed">
      {parseChatText(text).map((block, i) =>
        block.type === "p" ? (
          <p key={i}>
            {block.lines.map((line, j) => (
              <Fragment key={j}>
                {j > 0 && <br />}
                <Inline text={line} />
              </Fragment>
            ))}
          </p>
        ) : (
          (() => {
            const List = block.type === "ul" ? "ul" : "ol";
            return (
              <List key={i} className={`space-y-1 pl-5 ${block.type === "ul" ? "list-disc" : "list-decimal"}`}>
                {block.lines.map((line, j) => (
                  <li key={j} className="pl-0.5 marker:text-slate-400">
                    <Inline text={line} />
                  </li>
                ))}
              </List>
            );
          })()
        ),
      )}
    </div>
  );
}
