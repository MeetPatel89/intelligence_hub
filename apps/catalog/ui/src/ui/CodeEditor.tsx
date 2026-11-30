/** Lazy entry to the CodeMirror editor, so screens without code do not download it. */
import { lazy, Suspense, type ComponentProps } from "react";
import type { Language, Problem } from "./codemirror";

export type { Language, Problem };
const Editor = lazy(() => import("./codemirror").then(m => ({ default: m.CodeEditor })));
const Diff = lazy(() => import("./codemirror").then(m => ({ default: m.DiffView })));
const loading = <p className="muted small">Loading editor…</p>;

export function CodeEditor(props: ComponentProps<typeof Editor>) {
  return <Suspense fallback={loading}><Editor {...props} /></Suspense>;
}

export function DiffView(props: ComponentProps<typeof Diff>) {
  return <Suspense fallback={loading}><Diff {...props} /></Suspense>;
}
