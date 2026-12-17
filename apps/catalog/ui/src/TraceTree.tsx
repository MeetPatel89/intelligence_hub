import { useLayoutEffect, useRef, useState, type MouseEventHandler, type ReactNode } from "react";
import { IconButton, Link } from "./ui";
import { ChartNoAxesGantt, ChevronDown, ChevronRight, Cpu, Database, FileCode, GitBranch, Layers, ListChecks, ListTree, ScrollText, Search, Wrench } from "./ui/icons";
import { duration } from "./usage";
import { ancestors, StepLabel, StepStatus, TimeAxis, TimeBar, type Branch } from "./waterfall";

type Step = {
  name: string; kind?: string; status: string; start_ms: number; duration_ms: number | null;
};

const ICONS = { model: Cpu, tool: Wrench, retrieval: Search, sql: Database, context: ScrollText,
  step: Layers, plan: GitBranch, compile: FileCode, match: ListChecks };
type Kind = keyof typeof ICONS;

// Inline traces omit the kind, and some recorded pipeline stages have the generic "step" kind.
const STAGES: Record<string, Kind> = {
  "Match verified queries": "match", "Plan": "plan", "Search": "retrieval", "Run SQL": "sql",
  "Compile": "compile", "Model call": "model", "Writing the summary": "model", "Querying the result": "tool",
  "Conversation": "context", "Gathering context": "context", "Thinking": "model",
};

export function StepIcon({ step }: { step: { name: string; kind?: string } }) {
  const kind = step.kind && step.kind !== "step" && Object.hasOwn(ICONS, step.kind)
    ? step.kind as Kind : Object.hasOwn(STAGES, step.name) ? STAGES[step.name] : "step";
  const Icon = ICONS[kind];
  return <span className={`step-icon ${kind}`} aria-hidden="true"><Icon /></span>;
}

export function outcomeText(step: { name: string; detail?: Record<string, unknown> }) {
  return step.name === "Match verified queries" && step.detail?.outcome === "none" ? "No verified query matched." : null;
}

type TreeProps<T extends Step> = {
  steps: Branch<T>[];
  label: string;
  caption?: ReactNode;
  total: number;
  selected?: Branch<T>;
  link?: (step: T) => { path: string; onClick: MouseEventHandler<HTMLAnchorElement> };
  detail: (step: T) => ReactNode;
  tokens?: (step: T) => ReactNode;
};

/** The order and depth come from the recording. Only visibility is local to this view. */
export function TraceTree<T extends Step>({ steps, label, caption, total, selected, link, detail, tokens }: TreeProps<T>) {
  const [waterfall, setWaterfall] = useState(false);
  const [folded, setFolded] = useState<Set<number>>(new Set());
  const current = useRef<HTMLLIElement>(null);
  const path = ancestors(selected);
  const hiddenBy = path.find(parent => folded.has(parent.index));

  // A deep link or back navigation can address a child of a closed branch.
  useLayoutEffect(() => {
    if (hiddenBy) setFolded(new Set([...folded].filter(i => !path.some(parent => parent.index === i))));
  }, [selected?.index]);
  useLayoutEffect(() => {
    current.current?.scrollIntoView({ block: "nearest" });
  }, [selected?.index, hiddenBy?.index, waterfall]);

  const toggle = (index: number) => {
    const next = new Set(folded);
    if (next.has(index)) next.delete(index);
    else next.add(index);
    setFolded(next);
  };
  const hidden = new Set<Branch<T>>();
  const rows = steps.map(branch => {
    const { item: step, index, parent, hasChildren } = branch;
    if (parent && (folded.has(parent.index) || hidden.has(parent))) {
      hidden.add(branch);
      return null;
    }
    const closed = folded.has(index);
    const parentName = parent?.item.name;
    const fields = <>
      <StepLabel branch={branch} icon={<StepIcon step={step} />} parentName={link ? undefined : parentName}>
        <span className="step-name"><span className="step-title">{step.name}</span> <StepStatus status={step.status} /></span>
        {detail(step)}
      </StepLabel>
      <span className="trace-numbers">
        <span><span className="sr-only">Duration </span>{duration(step.duration_ms)}</span>
        <span className={link ? "sr-only" : "tiny"}>Start {duration(step.start_ms)}</span>
        {tokens?.(step)}
      </span>
      {waterfall && <TimeBar step={step} total={total} group={hasChildren} />}
    </>;
    const Chevron = closed ? ChevronRight : ChevronDown;
    return <li key={index} ref={branch === selected ? current : undefined}
      className={`trace-entry ${step.status}${closed ? " folded" : ""}${hiddenBy === branch ? " contains-current" : ""}`}>
      {link ? <Link {...link(step)} className="trace-line" aria-current={branch === selected || undefined}
        aria-description={parentName && `Nested under ${parentName}`}>{fields}</Link>
        : <div className="trace-line">{fields}</div>}
      {hasChildren && <IconButton variant="text" size="small" className="trace-fold"
        label={`${closed ? "Expand" : "Collapse"} ${step.name}${hiddenBy === branch ? ", contains selected step" : ""}`}
        aria-expanded={!closed} onClick={() => toggle(index)}><Chevron aria-hidden="true" /></IconButton>}
    </li>;
  });

  return <div className={`trace-explorer${waterfall ? " waterfall" : ""}`}>
    <div className="trace-toolbar">
      <div className="cluster"><b>{link ? "Trace" : "Steps"}</b>{caption}</div>
      <div role="group" aria-label="Trace view" className="trace-switch">
        <button type="button" aria-pressed={!waterfall} onClick={() => setWaterfall(false)}><ListTree aria-hidden="true" />Tree</button>
        <button type="button" aria-pressed={waterfall} onClick={() => setWaterfall(true)}><ChartNoAxesGantt aria-hidden="true" />Waterfall</button>
      </div>
    </div>
    <div className="trace-scroll" tabIndex={0} role="region" aria-label={`${label} scroll area`}>
      {waterfall && <div className="trace-axis"><span>Elapsed time</span><TimeAxis total={total} /></div>}
      <ol className="trace-tree" aria-label={label}>{rows}</ol>
      {waterfall && steps.some(step => step.hasChildren) && <div className="time-note">Parent durations include nested steps.</div>}
    </div>
  </div>;
}
