import { useEffect, useRef, useState } from "react";
import { api, qs } from "./api";
import { useApp, useLoad } from "./state";
import { AnswerForm, Badge, CertBadges, Collapsible, ProposalCards, ROLE_LABEL, RichText, Tabs, refLabel } from "./components";

export function RightPanel() {
  const { rightTab, setRightTab } = useApp();
  return (
    <aside className={`right${rightTab === "hidden" ? " collapsed" : ""}`}>
      {rightTab === "hidden" ? (
        <button className="link" onClick={() => setRightTab("assistant")} title="Show assistant and inspector">◂ Assistant</button>
      ) : <div className="row">
        <div className="grow"><Tabs tabs={["assistant", "inspector"]} active={rightTab} onChange={setRightTab} /></div>
        <button className="link" onClick={() => setRightTab("hidden")} title="Hide panel">▸</button>
      </div>}
      <Assistant hidden={rightTab !== "assistant"} />
      {rightTab === "inspector" && <Inspector />}
    </aside>
  );
}

function selectionLabel(model: any, sel: any) {
  if (!sel) return "nothing selected";
  return refLabel(model, `${sel.kind}:${sel.id}${sel.sub ? "/" + sel.sub : ""}`);
}

/** What would be affected by changing the selection: verified examples and other datasets' relationships. */
function dependents(model: any, sel: any): string[] {
  if (!model || sel.kind !== "dataset") return [];
  const [section, subId] = (sel.sub || "").split("/");
  const out: string[] = [];
  for (const ex of Object.values<any>(model.elements.verified_example)) {
    const ops: any[] = ex.expects?.operations || [];
    const hit =
      section === "relationships" ? ops.some((o) => (Object.values(o)[0] as any)?.relationship === subId)
      : section === "fields" ? ops.some((o) => o.filter && [subId, `${sel.id}.${subId}`].includes(o.filter.field))
      : ex.expects?.dataset === sel.id;
    if (hit) out.push(`Verified example: “${ex.question}”`);
  }
  for (const o of Object.values<any>(model.elements.dataset)) {
    for (const r of o.relationships) {
      if (!section && o.id !== sel.id && r.to === sel.id) out.push(`Relationship from ${o.label}: ${r.label}`);
      if (section === "fields" && ((o.id === sel.id && r.match.some((p: string[]) => p[0] === subId)) || (r.to === sel.id && r.match.some((p: string[]) => p[1] === subId))))
        out.push(`Match condition of ${o.label} › ${r.label}`);
    }
  }
  return out;
}

type Msg = { role: "user" | "assistant"; content: string; result?: any };

function Assistant({ hidden }: { hidden: boolean }) {
  const { selection, csId, setCsId, model, toast, refreshAll, assistantSeed, setAssistantSeed, status, user, domain, route, workbench } = useApp();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const query = route.page === "query" && route.query.get("mode") !== "compare" ? workbench.query : null;

  const send = async (text: string) => {
    if (!text.trim()) return;
    const next: Msg[] = [...messages, { role: "user", content: text }];
    setMessages(next);
    setInput("");
    setBusy(true);
    try {
      const res = await api.post("/api/assistant", {
        messages: next.map((m) => ({ role: m.role, content: m.content })),
        selection: query || !selection ? { domain } : { ...selection, domain },
        ...(query && { workbench: query }),
        cs_id: csId,
      });
      if (res.change_set_id && res.change_set_id !== csId) setCsId(res.change_set_id);
      setMessages([...next, { role: "assistant", content: res.reply, result: res }]);
      refreshAll(); // Every completed turn contributes to the review metrics, including explanations.
    } catch (e: any) {
      toast(e.message, "err");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (assistantSeed && !busy) {
      send(assistantSeed);
      setAssistantSeed(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [assistantSeed, busy]);

  useEffect(() => {
    // Braces matter: scrollIntoView returns a Promise in newer Chromium, and React would call it as a cleanup.
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages]);

  const chips = !domain ? ["How do I create a domain?"]
    : query ? ["Explain this query", "What should I model next?"]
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
      <div className="muted small">
        Working on: <b>{query ? `Query workbench · ${query.question || query.sql.trim().split("\n")[0].slice(0, 100) || "Empty SQL editor"}` : selectionLabel(model, selection)}</b>
        {csId ? ` · change set ${csId}` : ""}
      </div>
      <div className="messages">
        {messages.length === 0 && (
          <div className="muted small pad">
            {!domain ? "Start by naming the business area you want to model."
              : query ? "Ask about this SQL, its findings, or which draft change to make next."
              : "Select a dataset to discuss its fields, relationships and questions for its owners."}
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>
            <RichText text={m.content} />
            {m.result?.proposals?.length > 0 && <ProposalCards proposals={m.result.proposals} compact />}
            {m.result?.questions?.map(
              (q: any) =>
                q && (
                  <div key={q.id} className="question-chip">
                    ❓ Asked {ROLE_LABEL[q.ask_role]}: {q.text}
                  </div>
                ),
            )}
            {m.result && (
              <Collapsible title={<span className="small muted">What I looked at ({m.result.context_sections.length} context sections, {m.result.tool_log.length} tool calls)</span>}>
                <div className="small">
                  <b>Context:</b> {m.result.context_sections.join(" · ")}
                </div>
                {m.result.context_budget && <div className="small muted">
                  Context estimate: {m.result.context_budget.used.toLocaleString()} / {m.result.context_budget.limit.toLocaleString()}
                  {" "}(conservative UTF-8 estimate). Retrieval: {m.result.retrieval?.mode || "lexical"}.
                  {m.result.context_budget.model_calls != null && <div>
                    Model requests {m.result.context_budget.model_calls.toLocaleString()}
                    {" · "}Largest input estimate {m.result.context_budget.peak.toLocaleString()}
                    {" · "}Context refreshes {m.result.context_budget.continuation_restarts.toLocaleString()}
                  </div>}
                  {m.result.context_budget.peak_provider_data_bytes != null && <div>
                    At the largest estimate, provider continuation data used {m.result.context_budget.peak_provider_data_bytes.toLocaleString()} bytes
                    {" and tool results used "}{m.result.context_budget.peak_tool_result_bytes.toLocaleString()} bytes.
                  </div>}
                  {m.result.context_budget.provider_usage?.input_tokens > 0 && <div>
                    Reported tokens across requests {m.result.context_budget.provider_usage.input_tokens.toLocaleString()} input
                    {" · "}{m.result.context_budget.provider_usage.output_tokens.toLocaleString()} output.
                  </div>}
                  {m.result.context_budget.history_summarized && " Older conversation shown as excerpts."}
                  {m.result.context_budget.omitted?.length > 0 && <div>Omitted to fit: {m.result.context_budget.omitted.join(" · ")}</div>}
                  {m.result.retrieval?.warnings?.map((warning: string) => <div key={warning}>{warning}</div>)}
                </div>}
                {m.result.tool_log.map((t: any, j: number) => (
                  <div key={j} className="mono tiny">
                    {t.tool}({JSON.stringify(t.args).slice(0, 120)})
                  </div>
                ))}
              </Collapsible>
            )}
          </div>
        ))}
        {busy && <div className="muted small">Thinking…</div>}
        <div ref={endRef} />
      </div>
      <div className="chips">
        {chips.map((c) => (
          <button key={c} className="chip" onClick={() => send(c)} disabled={busy}>
            {c}
          </button>
        ))}
      </div>
      <form
        className="row gap"
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
      >
        <input className="grow" value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask the modeling assistant…" />
        <button className="btn primary" disabled={busy}>
          Send
        </button>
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
      <div className="row gap">
        <input className="grow" value={askText} onChange={(e) => setAskText(e.target.value)} placeholder="Ask someone about this…" />
        <select value={askRole} onChange={(e) => setAskRole(e.target.value)}>
          <option value="business_owner">business owner</option>
          <option value="developer">developer</option>
          <option value="reviewer">reviewer</option>
        </select>
        <button className="btn small" disabled={!askText} onClick={ask}>
          Ask
        </button>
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
