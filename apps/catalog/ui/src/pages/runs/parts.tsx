import { createContext, useContext, type ReactNode } from "react";
import { Badge, CopyButton, type Tone } from "../../ui";
import { bodyText, isStub, missingNote, words, type Content, type Message, type RunRow, type Stub } from "./shared";

/** The bodies of the run being shown, for every block below it. */
export const RunContent = createContext<{
  content: Content; state: RunRow["content_state"]; highlightJson?: boolean; assistantChangeSet?: string | null;
}>({ content: null, state: "captured" });

/** Keep the original spelling and whitespace, including large numeric identifiers.
 * Large payloads stay plain to bound the number of elements in each message. */
function JsonText({ text }: { text: string }) {
  if (text.length > 64_000 || !/^\s*[\[{]/.test(text)) return text;
  try { JSON.parse(text); } catch { return text; }
  const tokens: ReactNode[] = [];
  let end = 0;
  for (const match of text.matchAll(/"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null/g)) {
    if (tokens.length >= 4000) return text;
    const token = match[0];
    tokens.push(text.slice(end, match.index));
    end = match.index + token.length;
    const kind = token[0] !== '"' ? "literal" : /^\s*:/.test(text.slice(end)) ? "key" : "string";
    tokens.push(<span key={end} className={`json-${kind}`}>{token}</span>);
  }
  return <code>{tokens}{text.slice(end)}</code>;
}

/** One body of a run: a prompt, a message, arguments, a result. Says so when it was not kept. */
export function Body({ title, value, note, tone, code = true }: {
  title?: ReactNode; value: Stub | string | null | undefined; note?: ReactNode; tone?: Tone; code?: boolean }) {
  const { content, state, highlightJson } = useContext(RunContent);
  if (value == null || value === "") return null;
  const text = isStub(value) ? bodyText(content, value) : value;
  return <div className={`run-body${tone === "danger" ? " danger" : ""}`}>
    {(title || text != null) && <div className="row between gap run-body-head">
      <span className="small">{title && <b>{title}</b>} {note && <Badge tone={tone}>{note}</Badge>}</span>
      {text != null && <CopyButton text={text} label={`Copy ${typeof title === "string" ? title.toLowerCase() : "text"}`} />}
    </div>}
    {text == null ? <p className="run-missing small">{missingNote(value as Stub, state)}</p>
      : code ? <pre className="code-block" tabIndex={0}>{highlightJson ? <JsonText text={text} /> : text}</pre> : <p className="run-prose">{text}</p>}
  </div>;
}

/** Short facts as a definition list. Entries without a value are left out. */
export function Facts({ items }: { items: [string, ReactNode][] }) {
  const shown = items.filter(([, value]) => value != null && value !== "" && value !== false);
  return shown.length ? <dl className="facts">{shown.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{value === true ? "Yes" : value}</dd></div>)}</dl> : null;
}

const ROLES: Record<string, string> = { system: "System", user: "User", assistant: "Assistant", tool: "Tool result" };

/** Messages in the order the model received them. `fresh` marks the ones the previous call did not carry. */
export function Transcript({ messages, fresh, label }: { messages: Message[]; fresh?: Set<number>; label: string }) {
  return <ol className="run-transcript" aria-label={label}>{messages.map((message, index) =>
    <li key={index} className={`run-message ${message.role}`}>
      <MessageBody message={message} heading={<span className="run-message-head">
        <span className="run-role">{ROLES[message.role] || words(message.role)}</span>
        {message.tool_call_id && <span className="mono tiny muted">{message.tool_call_id}</span>}
        {fresh?.has(index) && <Badge tone="draft">new in this call</Badge>}
      </span>} />
    </li>)}</ol>;
}

export function MessageBody({ message, heading }: { message: Message; heading: ReactNode }) {
  const empty = !message.text && !message.tool_calls?.length && !message.reasoning?.length;
  const textFirst = message.text && !message.reasoning?.length;
  return <div className="run-message-body">
    {!textFirst && heading}
    {message.reasoning?.map((summary, index) => <Body key={index} title="Reasoning summary" value={summary} code={false} />)}
    <Body title={textFirst ? heading : undefined} value={message.text} />
    {message.tool_calls?.map(call => <Body key={call.id} value={call.arguments}
      title={<>Calls <span className="mono">{call.name}</span> <span className="mono tiny muted">{call.id}</span></>} />)}
    {!!message.opaque_bytes && <p className="small muted">Carries {message.opaque_bytes.toLocaleString()} bytes of provider continuation state, which is not stored.</p>}
    {empty && <p className="small muted">Empty message.</p>}
  </div>;
}
