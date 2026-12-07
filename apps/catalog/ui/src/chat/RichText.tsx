import type { CSSProperties, ReactNode } from "react";
import { CopyButton } from "../ui";

// Inline marks, in order of precedence: code, bold, emphasis, [label](link), bare link. Emphasis needs
// non-space text inside the asterisks and no word character beside them, so "SELECT * FROM a * b" stays as written.
const INLINE = new RegExp([
  "(`[^`\\n]+`",
  "\\*\\*[^*\\n]+?\\*\\*",
  "(?<![\\w*])\\*[^\\s*](?:[^*\\n]*[^\\s*])?\\*(?![\\w*])",
  "\\[[^\\]\\n]+\\]\\((?:https?:\\/\\/|#\\/)[^\\s)]+\\)",
  "https?:\\/\\/[^\\s<>()]*[^\\s<>().,;:!?'\"])",
].join("|"), "g");

function link(url: string, label: ReactNode, key: number) {
  return url.startsWith("#/") ? <a key={key} href={url}>{label}</a>
    : <a key={key} href={url} target="_blank" rel="noopener noreferrer">{label}</a>;
}

function inline(text: string): ReactNode[] {
  return text.split(INLINE).map((part, i) => {
    if (i % 2 === 0) return part;
    if (part.startsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
    if (part.startsWith("**")) return <b key={i}>{inline(part.slice(2, -2))}</b>;
    if (part.startsWith("*")) return <i key={i}>{inline(part.slice(1, -1))}</i>;
    if (part.startsWith("[")) {
      const split = part.lastIndexOf("](");
      return link(part.slice(split + 2, -1), inline(part.slice(1, split)), i);
    }
    return link(part, part, i);
  });
}

type Item = { marker: string; depth: number; text: string };
type Block =
  | { kind: "text"; text: string }
  | { kind: "heading"; text: string }
  | { kind: "code"; text: string }
  | { kind: "list"; items: Item[] };

const FENCE = /^\s*```/;
const BULLET = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;
const HEADING = /^#{1,6}\s+(.*)$/;
const TABLE = /^\s*\|.*\|\s*$/;

function blocks(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let text: string[] = [];
  const flush = () => { if (text.length) out.push({ kind: "text", text: text.join("\n") }); text = []; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (FENCE.test(line)) {
      flush();
      const code: string[] = [];
      for (i++; i < lines.length && !FENCE.test(lines[i]); i++) code.push(lines[i]);
      out.push({ kind: "code", text: code.join("\n") });
    } else if (TABLE.test(line) && TABLE.test(lines[i + 1] || "")) {
      flush();
      const rows = [line];
      while (TABLE.test(lines[i + 1] || "")) rows.push(lines[++i]);
      out.push({ kind: "code", text: rows.join("\n") });
    } else if (BULLET.test(line)) {
      flush();
      const items: Item[] = [];
      for (; i < lines.length && lines[i].trim(); i++) {
        const m = BULLET.exec(lines[i]);
        if (m) items.push({ marker: /\d/.test(m[2]) ? m[2] : "•", depth: Math.min(3, Math.floor(m[1].length / 2)), text: m[3] });
        else if (/^\s/.test(lines[i])) items[items.length - 1].text += "\n" + lines[i].trim();
        else break;
      }
      i--;
      out.push({ kind: "list", items });
    } else if (HEADING.test(line)) {
      flush();
      out.push({ kind: "heading", text: HEADING.exec(line)![1] });
    } else if (!line.trim()) flush();
    else text.push(line);
  }
  flush();
  return out;
}

/** Renders assistant text: paragraphs, lists, code, links, **bold** and *emphasis*. Anything else stays as written.
 * Headings render as bold lines so a reply never disturbs the page's heading order. */
export function RichText({ text }: { text: string }) {
  return <div className="rich-text">
    {blocks(text || "").map((block, i) =>
      block.kind === "code" ? <div key={i} className="rich-code">
          <pre className="code-block">{block.text}</pre><CopyButton text={block.text} label="Copy code" />
        </div>
      : block.kind === "list" ? <ul key={i} className="rich-list">
          {block.items.map((item, j) => <li key={j} style={{ "--depth": item.depth } as CSSProperties}>
            <span className="rich-marker">{item.marker}</span><span>{inline(item.text)}</span>
          </li>)}
        </ul>
      : block.kind === "heading" ? <p key={i}><b>{inline(block.text)}</b></p>
      : <p key={i}>{inline(block.text)}</p>)}
  </div>;
}
