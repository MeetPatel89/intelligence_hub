/** One code editor for every YAML, JSON and SQL surface, built on CodeMirror 6.
 *
 * Colours come from the design tokens (CSS variables), so the editor follows the app's light and dark themes
 * and the style check stays clean. Server diagnostics are shown as line markers with their message. */
import { useEffect, useRef } from "react";
import { EditorState, type Extension } from "@codemirror/state";
import { EditorView, drawSelection, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers } from "@codemirror/view";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { HighlightStyle, bracketMatching, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { lintGutter, setDiagnostics, type Diagnostic } from "@codemirror/lint";
import { yaml } from "@codemirror/lang-yaml";
import { json } from "@codemirror/lang-json";
import { sql } from "@codemirror/lang-sql";
import { MergeView } from "@codemirror/merge";
import { tags } from "@lezer/highlight";

export type Language = "yaml" | "json" | "sql";
export type Problem = { line?: number | null; message: string; severity?: "error" | "warning" | "info" };

const highlight = HighlightStyle.define([
  { tag: [tags.propertyName, tags.definition(tags.propertyName)], color: "var(--brand)" },
  { tag: [tags.keyword, tags.operatorKeyword, tags.bool, tags.null], color: "var(--accent)" },
  { tag: [tags.string, tags.special(tags.string)], color: "var(--success-fg)" },
  { tag: [tags.number], color: "var(--warning-fg)" },
  { tag: [tags.comment, tags.meta], color: "var(--text-muted)", fontStyle: "italic" },
  { tag: [tags.invalid], color: "var(--danger-fg)" },
]);

const theme = EditorView.theme({
  "&": {
    color: "var(--text)", backgroundColor: "var(--surface)", fontSize: "var(--text-sm)",
    border: "var(--line) solid var(--border-control)", borderRadius: "var(--radius-md)",
  },
  "&.cm-focused": { outline: "var(--line-strong) solid var(--focus)", outlineOffset: "var(--line)" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.5" },
  ".cm-content": { caretColor: "var(--text)" },
  ".cm-gutters": { backgroundColor: "var(--surface-subtle)", color: "var(--text-muted)", border: "none" },
  ".cm-activeLine, .cm-activeLineGutter": { backgroundColor: "var(--accent-soft)" },
  ".cm-selectionBackground, &.cm-focused .cm-selectionBackground": { backgroundColor: "var(--highlight)" },
  ".cm-tooltip": { backgroundColor: "var(--surface)", color: "var(--text)", border: "var(--line) solid var(--border)" },
  ".cm-diagnostic-error": { borderLeftColor: "var(--danger-fg)" },
  ".cm-diagnostic-warning": { borderLeftColor: "var(--warning-fg)" },
  ".cm-lintRange-error": { textDecorationColor: "var(--danger-fg)" },
  ".cm-changedLine": { backgroundColor: "var(--success-soft)" },
  ".cm-deletedChunk": { backgroundColor: "var(--danger-soft)" },
  ".cm-changedText": { background: "var(--success-border)" },
  ".cm-deletedText": { background: "var(--danger-border)" },
  ".cm-collapsedLines": { color: "var(--text-muted)", background: "var(--surface-subtle)" },
});

const languages: Record<Language, () => Extension> = { yaml, json, sql: () => sql() };

function base(language: Language, label: string, readOnly: boolean): Extension[] {
  return [
    lineNumbers(), highlightActiveLineGutter(), history(), drawSelection(), indentOnInput(), bracketMatching(),
    highlightActiveLine(), syntaxHighlighting(highlight), keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
    languages[language](), theme, lintGutter(), EditorView.lineWrapping,
    EditorView.contentAttributes.of({ "aria-label": label, "aria-multiline": "true", spellcheck: "false" }),
    EditorState.readOnly.of(readOnly), EditorView.editable.of(!readOnly),
  ];
}

function diagnostics(state: EditorState, problems: Problem[]): Diagnostic[] {
  return problems.map(p => {
    const line = state.doc.line(Math.min(Math.max(p.line || 1, 1), state.doc.lines));
    return { from: line.from, to: line.to, severity: p.severity || "error", message: p.message };
  });
}

export function CodeEditor({ value, onChange, language = "yaml", label, readOnly = false, problems = [], minLines = 8 }: {
  value: string; onChange?: (text: string) => void; language?: Language; label: string;
  readOnly?: boolean; problems?: Problem[]; minLines?: number;
}) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const changed = useRef(onChange);
  changed.current = onChange;

  useEffect(() => {
    const editor = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: value,
        extensions: [...base(language, label, readOnly),
          EditorView.updateListener.of(u => { if (u.docChanged) changed.current?.(u.state.doc.toString()); })],
      }),
    });
    view.current = editor;
    return () => { editor.destroy(); view.current = null; };
  }, [language, label, readOnly]);

  // Text loaded or reverted outside the editor replaces the document without echoing a change.
  useEffect(() => {
    const editor = view.current;
    if (editor && editor.state.doc.toString() !== value) {
      editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: value } });
    }
  }, [value]);

  useEffect(() => {
    const editor = view.current;
    if (editor) editor.dispatch(setDiagnostics(editor.state, diagnostics(editor.state, problems)));
  }, [problems, value]);

  return <div className="code-editor" ref={host} style={{ minHeight: `calc(${minLines} * 1.5em)` }} />;
}

/** Read-only before/after comparison with unchanged lines collapsed. */
export function DiffView({ before, after, language = "yaml", label }: { before: string; after: string; language?: Language; label: string }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const merge = new MergeView({
      parent: host.current!,
      a: { doc: before, extensions: base(language, `${label} (before)`, true) },
      b: { doc: after, extensions: base(language, `${label} (after)`, true) },
      collapseUnchanged: { margin: 3, minSize: 6 },
      gutter: true,
    });
    return () => merge.destroy();
  }, [before, after, language, label]);
  return <div className="code-diff" role="region" aria-label={label} ref={host} />;
}
