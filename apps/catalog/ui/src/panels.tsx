import { useEffect, useRef, useState } from "react";
import { relationshipsOf } from "./model";
import { api, qs } from "./api";
import { Activity, useActivity, type ActivityRun } from "./activity";
import { selectionFromRef, useApp, useLoad, type Selection } from "./state";
import { AnswerForm, CertBadges, ProposalCards, ROLE_LABEL, RichText, refLabel } from "./components";

import { Badge, Button, Disclosure, EmptyState, IconButton, Tabs } from "./ui";
import { MessageSquare, Square, X } from "./ui/icons";
import { RunUsage } from "./usage";

export function RightPanel() {
  const { rightTab, setRightTab, user } = useApp();
  const close = () => {
    setRightTab("hidden");
    document.getElementById("assistant-toggle")?.focus();
  };
  return (
    <aside id="catalog-side-panel" className="right" aria-label="Catalog side panel" hidden={rightTab === "hidden"} onKeyDown={event => {
      if (event.key === "Escape" && !event.defaultPrevented) close();
    }}>
      <div className="panel-header">
        <div className="grow"><Tabs label="Side panel tabs" tabs={["Assistant", "Inspector"]} active={rightTab === "assistant" ? "Assistant" : "Inspector"} onChange={tab => setRightTab(tab.toLowerCase())} /></div>
        <IconButton label="Close side panel" size="small" variant="text" onClick={close}><X aria-hidden="true" /></IconButton>
      </div>
      <Assistant key={user.name + ":" + user.role} hidden={rightTab !== "assistant"} />
      {rightTab === "inspector" && <Inspector />}
    </aside>
  );
}

function selectionLabel(model: any, selection: Selection) {
  if (!selection) return "nothing selected";
  const { kind, id, sub } = selection;
  return refLabel(model, `${kind}:${id}${sub ? "/" + sub : ""}`);
}

/** What would be affected by changing the selection: tests and relationships that use it. */
function dependents(model: any, sel: any): string[] {
  if (!model) return [];
  const out: string[] = [];
  if (sel.kind === "relationship") {
    for (const ex of Object.values<any>(model.elements.test || {}))
      if ((ex.expects?.operations || []).some((o: any) => (Object.values(o)[0] as any)?.relationship === sel.id))
        out.push(`Test: “${ex.question}”`);
    return out;
  }
  if (sel.kind !== "dataset") return [];
  const [section, subId] = (sel.sub || "").split("/");
  for (const ex of Object.values<any>(model.elements.test || {})) {
    const ops: any[] = ex.expects?.operations || [];
    const hit = section === "fields" ? ops.some((o) => o.filter && o.filter.field === subId && ex.expects?.dataset === sel.id)
      : ex.expects?.dataset === sel.id;
    if (hit) out.push(`Test: “${ex.question}”`);
  }
  for (const { rel, pairs } of relationshipsOf(model, sel.id)) {
    if (!section) out.push(`Relationship: ${rel.label}`);
    else if (section === "fields" && pairs.some(([mine]) => mine === subId)) out.push(`Match field of ${rel.label}`);
  }
  return out;
}

type Msg = { role: "user" | "assistant"; content: string; result?: any; activity?: ActivityRun | null };

function Assistant({ hidden }: { hidden: boolean }) {
  const { selection, csId, setCsId, model, toast, refreshAll, assistantSeed, setAssistantSeed, status, user, domain, route,
    workbench, studioFocus, studioSource } = useApp();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const activity = useActivity();
  const stopper = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stopper.current?.abort(); };
  }, []);
  const inStudio = route.page === "studio";
  const focus = inStudio && studioFocus?.route === route ? studioFocus : null;
  const inEvidence = inStudio && (route.parts[1] === "evidence" || route.query.get("from")?.startsWith("studio/evidence"));
  const session = route.query.get("session") || route.parts[1];
  const sessionQuery = inStudio && studioSource?.session === session ? studioSource?.query : undefined;
  const query = focus?.query === null ? undefined :
    focus?.query || (inEvidence && workbench.query.sql.trim() ? workbench.query : sessionQuery);
  const targetDomain = focus?.domain || domain;
  const targetSelection = inStudio ? selectionFromRef(focus?.ref || "") : selection;
  const wrongDraft = focus?.csId !== undefined && focus.csId !== csId;
  const objectLabel = focus?.label || (!inStudio && selection && selectionLabel(model, selection));
  const queryLabel = query && (query.question || query.sql.trim().split("\n")[0].slice(0, 100));

  const canSend = !busy && !wrongDraft && user.role !== "viewer";
  const send = async (text: string, fromComposer = false) => {
    if (!text.trim() || !canSend) return;
    const next: Msg[] = [...messages, { role: "user", content: text }];
    setMessages(next);
    if (fromComposer) setInput("");
    setBusy(true);
    const stop = new AbortController();
    stopper.current = stop;
    activity.start();
    try {
      const res = await api.stream("/api/assistant", {
        messages: next.map((m) => ({ role: m.role, content: m.content })),
        selection: { ...targetSelection, domain: targetDomain },
        ...(query && { workbench: query }),
        cs_id: csId,
      }, { onEvent: activity.onEvent, signal: stop.signal });
      if (!mounted.current) return;
      if (res.change_set_id && res.change_set_id !== csId) setCsId(res.change_set_id, csId);
      setMessages([...next, { role: "assistant", content: res.reply, result: res, activity: activity.finish() }]);
      refreshAll(); // Every completed turn contributes to the review metrics, including explanations.
    } catch (e: any) {
      if (!mounted.current) return;
      if (stop.signal.aborted) {
        // The server stops the run at its next step; anything it already drafted is saved for review.
        setMessages([...next, { role: "assistant", activity: activity.finish(true),
          content: "Stopped. Any proposals or owner questions I had already created are saved for review." }]);
        refreshAll();
      } else {
        activity.finish();
        toast(e?.message || "The assistant could not answer.", "err");
      }
    } finally {
      if (stopper.current === stop) stopper.current = null;
      if (mounted.current) setBusy(false);
    }
  };

  useEffect(() => {
    if (assistantSeed && !busy && !hidden && !wrongDraft && user.role !== "viewer") {
      send(assistantSeed);
      setAssistantSeed(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [assistantSeed, busy, hidden, wrongDraft, user.role]);

  useEffect(() => {
    // Braces matter: scrollIntoView returns a Promise in newer Chromium, and React would call it as a cleanup.
    if (!hidden) endRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages, hidden, activity.run]);

  const chips = query ? ["Explain this query", "What should I model next?"]
    : !targetDomain && !inStudio ? ["How do I create a domain?"]
    : inStudio && !targetSelection ? ["How do I model a business question?"]
    : status?.llm?.tools
    ? ["Model this dataset with me", "Draft descriptions for the fields", "Suggest relationships", "Explain this"]
    : ["interview", "describe fields", "suggest relationships", "explain"];

  if (user.role === "viewer")
    return (
      <div className="assistant" hidden={hidden}>
        <div className="muted small pad">
          The modeling assistant drafts changes to the catalog, so it is available to business owners, developers and reviewers. As a viewer you can ask
          questions on the Verify page and report a problem on any step of an answer.
        </div>
      </div>
    );

  return (
    <div className="assistant" hidden={hidden}>
      <div className="muted small assistant-context">
        <b>{objectLabel || (inStudio ? "Knowledge Studio" : "Catalog")}</b>
        {queryLabel && <div>Query · {queryLabel}</div>}
        {csId && <div>Change set · {csId}</div>}
        {wrongDraft && <div>Switch to {focus.csId || "the published catalog"} to discuss this page.</div>}
      </div>
      <div className="messages" role="log" aria-label="Assistant conversation" aria-busy={busy}>
        {messages.length === 0 && (
          <EmptyState>
            {query ? "Ask about this SQL, its findings, or which draft change to make next."
              : inStudio ? "Ask about a business question, a query, or a definition you’re editing."
              : !targetDomain ? "Start by naming the business area you want to model."
              : "Select a dataset to discuss its fields, relationships and questions for its owners."}
          </EmptyState>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            {m.activity && <Activity run={m.activity} />}
            <RichText text={m.content} />
            {m.result?.proposals?.length > 0 && <ProposalCards proposals={m.result.proposals} compact />}
            {m.result?.questions?.map(
              (q: any) =>
                q && (
                  <div key={q.id} className="question-chip">
                    <MessageSquare className="inline-icon" aria-hidden="true" /> Asked {ROLE_LABEL[q.ask_role]}: {q.text}
                  </div>
                ),
            )}
            {m.result && (
              <Disclosure title={<span className="small muted">What I looked at ({m.result.context_sections.length} context sections, {m.result.tool_log.length} tool calls)</span>}>
                <div className="small">
                  <b>Context:</b> {m.result.context_sections.join(" · ")}
                </div>
                {m.result.context_budget && <RunUsage budget={m.result.context_budget} />}
                <div className="small muted">Retrieval · {m.result.retrieval?.mode || "lexical"}</div>
                {m.result.retrieval?.warnings?.map((warning: string) => <div className="small" key={warning}>{warning}</div>)}
                {m.result.tool_log.map((t: any, j: number) => (
                  <div key={j} className="mono tiny">
                    {t.tool}({JSON.stringify(t.args).slice(0, 120)})
                  </div>
                ))}
              </Disclosure>
            )}
          </div>
        ))}
        {busy && <Activity run={activity.run} live />}
        <div ref={endRef} />
      </div>
      <div className="chips">
        {chips.map((c) => (
          <Button key={c} className="chip" onClick={() => send(c)} disabled={busy || wrongDraft}>
            {c}
          </Button>
        ))}
      </div>
      <form
        className="row gap assistant-composer"
        onSubmit={(e) => {
          e.preventDefault();
          send(input, true);
        }}
      >
        <input id="assistant-composer" className="grow" value={input} onChange={(e) => setInput(e.target.value)}
          aria-label="Message to assistant" placeholder="Ask the modeling assistant…" />
        {busy
          ? <Button type="button" onClick={() => stopper.current?.abort()}><Square aria-hidden="true" /> Stop</Button>
          : <Button type="submit" variant="primary" disabled={wrongDraft || !input.trim()}>Send</Button>}
      </form>
    </div>
  );
}

function Inspector() {
  const { selection, model, user, toast, csId } = useApp();
  const ref = selection ? `${selection.kind}:${selection.id}` : null;
  const fullRef = selection?.sub ? `${ref}/${selection.sub}` : ref;
  // Memory is retrieved for exactly what is selected: a field or relationship shows its own decisions and questions.
  const [decisions] = useLoad(() => (fullRef ? api.get(`/api/decisions${qs({ element: fullRef })}`) : Promise.resolve([])), [fullRef]);
  const [questions, reloadQ] = useLoad(() => (fullRef ? api.get(`/api/questions${qs({ about: fullRef })}`) : Promise.resolve([])), [fullRef]);
  const [history] = useLoad(() => (selection ? api.get(`/api/history/${selection.kind}/${selection.id}`) : Promise.resolve([])), [ref]);
  const [askText, setAskText] = useState("");
  const [askRole, setAskRole] = useState("business_owner");

  if (!selection) return <div className="muted pad">Select a dataset, field or relationship to inspect it.</div>;
  const usedBy = dependents(model, selection);

  const ask = async () => {
    await api.post("/api/questions", { about: fullRef, text: askText, ask_role: askRole, cs_id: csId });
    setAskText("");
    toast("Question routed");
    reloadQ();
  };

  return (
    <div className="inspector">
      <h4>{selectionLabel(model, selection)}</h4>
      <div className="mono tiny muted">{fullRef}</div>
      {fullRef && <CertBadges refKey={fullRef} />}
      {selection.sub && <div className="muted tiny">Certified separately from the rest of {refLabel(model, ref)}.</div>}
      <h5>Questions</h5>
      {(questions || []).length === 0 && <div className="muted small">None.</div>}
      {(questions || []).map((q: any) => (
        <div key={q.id} className="question">
          <div>
            <Badge kind={q.status === "open" ? "warn" : "ok"}>{q.status}</Badge> for {ROLE_LABEL[q.ask_role]}
            {q.blocking && <Badge kind="err">blocking</Badge>}
          </div>
          <div>{q.text}</div>
          {q.status === "open" ? (
            (user.role === q.ask_role || user.role === "reviewer") && <AnswerForm q={q} onDone={reloadQ} />
          ) : (
            <div className="muted small">
              {q.answered_by}: {q.answer}
            </div>
          )}
        </div>
      ))}
      <div className="row gap wrap">
        <input className="grow" aria-label="Question for a catalog owner" value={askText} onChange={(e) => setAskText(e.target.value)} placeholder="Ask someone about this…" />
        <select aria-label="Route question to role" value={askRole} onChange={(e) => setAskRole(e.target.value)}>
          <option value="business_owner">business owner</option>
          <option value="developer">developer</option>
          <option value="reviewer">reviewer</option>
        </select>
        <Button size="small" disabled={!askText} onClick={ask}>
          Ask
        </Button>
      </div>
      <h5>Used by</h5>
      {usedBy.length === 0 && <div className="muted small">Nothing depends on this yet.</div>}
      <ul className="decisions">
        {usedBy.map((u, i) => <li key={i}>{u}</li>)}
      </ul>
      <h5>Decision log (memory)</h5>
      {(decisions || []).length === 0 && <div className="muted small">Nothing recorded yet.</div>}
      <ul className="decisions">
        {(decisions || []).map((d: any) => (
          <li key={d.id}>
            <Badge>{d.type}</Badge> {d.text} <span className="muted tiny">— {d.author}, {d.created_at.slice(0, 16)}</span>
            {d.element_changed && (
              <Badge kind="warn" title="The element was changed after this was recorded, so the decision may no longer apply as written. It is kept for context; revisit it before relying on it.">
                review: element changed since this was recorded
              </Badge>
            )}
          </li>
        ))}
      </ul>
      <h5>Revisions</h5>
      <ul className="decisions">
        {(history || []).map((h: any) => (
          <li key={h.revision}>
            rev {h.revision} in v{h.version} via {h.change_set_id} by {h.changed_by}
          </li>
        ))}
      </ul>
    </div>
  );
}
