import { useEffect, useId, useRef, useState } from "react";
import type { ProgressEvent } from "./api";
import { RichText } from "./components";
import { StepIcon } from "./TraceTree";
import { Check, ChevronDown, ChevronRight, CircleAlert, Square } from "./ui/icons";
import { branches, StepLabel } from "./waterfall";

/** What an agent did while a person waited: its steps and the notes the model wrote, in order. */
export type ActivityStep = {
  kind: "step"; id: number; label: string; detail?: string; depth: number;
  state: "running" | "done" | "error" | "stopped"; duration_ms?: number; error?: string;
};
export type ActivityThought = { kind: "thought"; source: "note" | "reasoning"; text: string; depth: number };
export type ActivityRun = { items: (ActivityStep | ActivityThought)[]; started: number; finished?: number; stopped?: boolean };

// Answer pipeline stages (trace span names) in the words a business user reads.
const LABELS: Record<string, string> = {
  "Match verified queries": "Checking approved questions",
  "Rank datasets": "Finding the right datasets",
  "Search": "Searching the catalog",
  "Plan": "Planning the query",
  "Model call": "Asking the model",
  "Compile": "Writing the SQL",
  "Run SQL": "Running the query",
};
const stageNames = new Map(Object.entries(LABELS).map(([name, label]) => [label, name]));

const OPEN_KEY = "activity.open";
const readOpen = () => { try { return localStorage.getItem(OPEN_KEY) !== "0"; } catch { return true; } };
const writeOpen = (open: boolean) => { try { localStorage.setItem(OPEN_KEY, open ? "1" : "0"); } catch { /* Kept for this view. */ } };

function apply(run: ActivityRun, e: ProgressEvent): ActivityRun {
  if (e.type === "thought") {
    const depth = [...run.items].reverse().find((i): i is ActivityStep => i.kind === "step" && i.state === "running")?.depth;
    return { ...run, items: [...run.items, { kind: "thought", source: e.source, text: e.text, depth: depth === undefined ? 0 : depth + 1 }] };
  }
  if (e.state === "start")
    return { ...run, items: [...run.items, { kind: "step", id: e.id, label: LABELS[e.label] || e.label, detail: e.detail, depth: e.depth, state: "running" }] };
  const { id, state, duration_ms, error } = e;
  return { ...run, items: run.items.map((i) => i.kind === "step" && i.id === id ? { ...i, state, duration_ms, error } : i) };
}

/** Collects one run's progress events. `finish` ends the run and returns what it did, to keep with the reply. */
export function useActivity() {
  const ref = useRef<ActivityRun | null>(null);
  const [run, setRun] = useState<ActivityRun | null>(null);
  const set = (next: ActivityRun | null) => { ref.current = next; setRun(next); };
  return {
    run,
    start: () => set({ items: [], started: Date.now() }),
    onEvent: (e: ProgressEvent) => { if (ref.current) set(apply(ref.current, e)); },
    finish: (stopped = false): ActivityRun | null => {
      const done = ref.current && {
        ...ref.current, finished: Date.now(), stopped,
        items: ref.current.items.map((i) => i.kind === "step" && i.state === "running" ? { ...i, state: stopped ? "stopped" as const : "done" as const } : i),
      };
      set(null);
      return done;
    },
  };
}

const seconds = (ms: number) => ms < 1000 ? `${Math.max(0.1, ms / 1000).toFixed(1)}s` : `${Math.round(ms / 1000)}s`;

function useElapsed(since: number, running: boolean) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  return Math.floor((now - since) / 1000);
}

function Timeline({ id, items, hidden }: { id: string; items: ActivityRun["items"]; hidden: boolean }) {
  return <ol id={id} className="activity-timeline" hidden={hidden}>
    {branches(items).map((branch, i) => {
      const { item, parent } = branch;
      const parentName = parent?.item.kind === "step" ? parent.item.label : undefined;
      if (item.kind === "thought") return <li key={i} className={`activity-thought ${item.source}`}>
        <StepLabel as="div" branch={branch} parentName={parentName}>
          {item.source === "reasoning" && <span className="sr-only">Reasoning: </span>}<RichText text={item.text.replace(/\n{2,}/g, "\n")} />
        </StepLabel>
      </li>;
      const icon = item.state === "done" ? <StepIcon step={{ name: stageNames.get(item.label) ?? item.label }} />
        : <span className="step-icon">{item.state === "running" ? <span className="activity-pulse" />
          : item.state === "error" ? <CircleAlert /> : <Square />}</span>;
      return <li key={i} className={`activity-step ${item.state}`}>
        <StepLabel branch={branch} icon={icon} parentName={parentName}>
          <span className="activity-step-text">
            <span className="step-title">{item.label}</span>
            {item.detail && <span className="activity-detail">{item.detail}</span>}
            {item.error && <span className="activity-error">{item.error}</span>}
          </span>
          <span className="sr-only">{item.state === "running" ? "in progress" : item.state}</span>
        </StepLabel>
        <span className="activity-time">
          {item.state === "done" && <Check aria-hidden="true" />}
          {item.duration_ms !== undefined && seconds(item.duration_ms)}
        </span>
      </li>;
    })}
  </ol>;
}

/** The thinking indicator while a run works (current step, elapsed time, expandable timeline), then a collapsed
 * "Thought for 12s" summary once it has finished. */
export function Activity({ run, live = false }: { run: ActivityRun | null | undefined; live?: boolean }) {
  const id = useId();
  const [open, setOpen] = useState(() => live && readOpen());
  const running = live && !!run && !run.finished;
  const elapsed = useElapsed(run?.started || Date.now(), running);
  if (!run || (!running && !run.items.length)) return null;
  const toggle = () => { setOpen(!open); if (live) writeOpen(!open); };
  const Chevron = open ? ChevronDown : ChevronRight;
  const steps = run.items.filter((i): i is ActivityStep => i.kind === "step");
  if (running) {
    const current = [...steps].reverse().find((s) => s.state === "running" && s.label !== "Thinking")
      || [...steps].reverse().find((s) => s.state === "running");
    const label = current?.label || "Thinking";
    return <div className="activity running" aria-busy="true">
      <button type="button" className="activity-toggle" aria-expanded={open} aria-controls={id} onClick={toggle}>
        <span className="activity-pulse" aria-hidden="true" />
        <span className="activity-label"><span className="activity-shimmer">{label}</span>
          {current?.detail && <span className="activity-detail">{current.detail}</span>}</span>
        {elapsed >= 2 && <span className="activity-time">{elapsed}s</span>}
        {run.items.length > 0 && <Chevron className="activity-chevron" aria-hidden="true" />}
      </button>
      <span className="sr-only" role="status">{label}</span>
      <Timeline id={id} items={run.items} hidden={!open || !run.items.length} />
    </div>;
  }
  const took = seconds((run.finished || Date.now()) - run.started);
  const counted = steps.filter((s) => s.depth === 0 && s.label !== "Thinking" && s.label !== "Gathering context").length;
  const summary = run.stopped ? `Stopped after ${took}` : `Thought for ${took}`;
  return <div className="activity">
    <button type="button" className="activity-toggle" aria-expanded={open} aria-controls={id} onClick={toggle}>
      <span className="activity-label">{summary}{counted > 0 && <span className="activity-detail">· {counted} main {counted === 1 ? "step" : "steps"}</span>}</span>
      <Chevron className="activity-chevron" aria-hidden="true" />
    </button>
    <Timeline id={id} items={run.items} hidden={!open} />
  </div>;
}
