import { Button, Field, IconButton, Link, Toolbar } from "./ui";
import { X } from "./ui/icons";
import { Dialog } from "./ui/Dialog";
import { useState } from "react";
import { api } from "./api";
import { useApp } from "./state";

const USES = [
  ["qualify", "Keep {base} that HAVE a matching {target}", "Qualify (EXISTS)"],
  ["exclude", "Keep {base} that have NO matching {target}", "Exclude (NOT EXISTS)"],
  ["enrich", "Add {target} details to each of the {base}, one per row", "Enrich (LEFT JOIN, at most one)"],
  ["expand", "Show one row per matching {target}", "Expand (detail rows)"],
];

export function RelationshipDialog({ dsId, relId, initial, onClose }: { dsId: string; relId?: string; initial?: any; onClose: () => void }) {
  const { model, edit, csId, toast, go } = useApp();
  const ds = model.elements.dataset[dsId];
  const existing = relId ? ds.relationships.find((r: any) => r.id === relId) : null;
  const [rel, setRel] = useState<any>(
    existing || {
      id: "", label: "", description: "", to: initial?.to || "", match: initial?.match || [["", ""]], conditions: [],
      uses: ["qualify"], cardinality: "many_to_many", keep_unmatched: true, ...initial,
    },
  );
  const [stats, setStats] = useState<any>(null);
  const target = model.elements.dataset[rel.to];
  const t = (s: string) => s.replaceAll("{base}", ds.label.toLowerCase()).replaceAll("{target}", (target?.label || "related rows").toLowerCase());
  const set = (patch: any) => setRel({ ...rel, ...patch });
  // Cardinality is asked as two plain questions and stored as the usual four-way value.
  const anyNumber = rel.cardinality === "one_to_many" || rel.cardinality === "many_to_many";
  const shared = rel.cardinality === "many_to_one" || rel.cardinality === "many_to_many";
  const setCard = (many: boolean, sh: boolean) => set({ cardinality: many ? (sh ? "many_to_many" : "one_to_many") : sh ? "many_to_one" : "one_to_one" });

  const check = async () => {
    try {
      setStats(await api.post("/api/technical/cardinality", { dataset: dsId, target: rel.to, match: rel.match, cs_id: csId }));
    } catch (e: any) {
      toast(e.message, "err");
    }
  };
  const save = async () => {
    const id = rel.id || `${dsId}_to_${rel.to}`;
    const body = { ...rel, id, label: rel.label || `${ds.label} to ${target?.label}` };
    const rels = existing ? ds.relationships.map((r: any) => (r.id === relId ? body : r)) : [...ds.relationships, body];
    await edit("dataset", dsId, { ...ds, relationships: rels }, undefined, { needs_confirmation_by: "reviewer" });
    onClose();
  };
  const remove = async () => {
    await edit("dataset", dsId, { ...ds, relationships: ds.relationships.filter((r: any) => r.id !== relId) });
    onClose();
  };

  return (
    <Dialog title={existing ? `Relationship: ${existing.label}` : `New relationship from ${ds.label}`} onClose={onClose} wide>
      <div className="stack">
        <Field>
          Related dataset
          <select value={rel.to} onChange={(e) => set({ to: e.target.value })} disabled={!!existing}>
            <option value="">choose…</option>
            {Object.values(model.elements.dataset).filter((d: any) => d.id !== dsId).sort((a: any, b: any) => Number(b.domain === ds.domain) - Number(a.domain === ds.domain)).map((d: any) => (
              <option key={d.id} value={d.id}>{d.label}</option>
            ))}
          </select>
        </Field>
        <div>
          <b>Rows match when (all must hold)</b>
          {rel.match.map((pair: string[], i: number) => (
            <Toolbar key={i}>
              <select value={pair[0]} onChange={(e) => set({ match: rel.match.map((p: any, j: number) => (j === i ? [e.target.value, p[1]] : p)) })}>
                <option value="">{ds.label} field…</option>
                {ds.fields.map((f: any) => <option key={f.id} value={f.id}>{f.label}</option>)}
              </select>
              =
              <select value={pair[1]} onChange={(e) => set({ match: rel.match.map((p: any, j: number) => (j === i ? [p[0], e.target.value] : p)) })}>
                <option value="">{target?.label || "target"} field…</option>
                {(target?.fields || []).map((f: any) => <option key={f.id} value={f.id}>{f.label}</option>)}
              </select>
              <IconButton label="Remove condition" variant="text" onClick={() => set({ match: rel.match.filter((_: any, j: number) => j !== i) })}><X aria-hidden="true" /></IconButton>
            </Toolbar>
          ))}
          <Button variant="text" onClick={() => set({ match: [...rel.match, ["", ""]] })}>+ Add condition</Button>
          <div className="muted small">
            Technical conditions (SQL, use <span className="mono">b.</span> for {ds.label} and <span className="mono">r.</span> for {target?.label || "target"}):
          </div>
          <input value={(rel.conditions || []).join(" AND ")} placeholder="e.g. r.is_current = 1"
            onChange={(e) => set({ conditions: e.target.value ? e.target.value.split(/\s+AND\s+/i) : [] })} />
          <div className="muted small">
            Logic involving a third dataset or non-equality rules?{" "}
            <Link path="studio/import" onClick={onClose}>Implement it as reviewed SQL in the Knowledge Studio</Link> instead of stretching this form.
          </div>
        </div>
        <div>
          <b>How will questions use this? (one or more)</b>
          {USES.map(([u, text, tech]) => (
            <label key={u} className="check">
              <input type="checkbox" checked={rel.uses.includes(u)}
                onChange={(e) => set({ uses: e.target.checked ? [...rel.uses, u] : rel.uses.filter((x: string) => x !== u) })} />
              {t(text)} <span className="muted small">→ {tech}</span>
            </label>
          ))}
          <label className="check">
            <input type="checkbox" checked={rel.keep_unmatched} onChange={(e) => set({ keep_unmatched: e.target.checked })} />
            When adding details or detail rows, still show {ds.label.toLowerCase()} with no match
          </label>
          {rel.uses.includes("expand") && (
            <div className="muted small">
              Expand changes what one result row means: one row for every match between {ds.label} and {target?.label || "the related dataset"}, instead of
              “{ds.row_meaning || `one row of ${ds.label}`}”.
            </div>
          )}
        </div>
        <div>
          <b>{t("How many {target} can one of the {base} match?")}</b>
          <div className="row gap wrap">
            <label className="check"><input type="radio" name="per" checked={!anyNumber} onChange={() => setCard(false, shared)} /> at most one</label>
            <label className="check"><input type="radio" name="per" checked={anyNumber} onChange={() => setCard(true, shared)} /> any number</label>
          </div>
          <b>{t("Can several {base} match the same {target} row?")}</b>
          <div className="row gap wrap">
            <label className="check"><input type="radio" name="shared" checked={shared} onChange={() => setCard(anyNumber, true)} /> yes</label>
            <label className="check"><input type="radio" name="shared" checked={!shared} onChange={() => setCard(anyNumber, false)} /> no, each is matched by one only</label>
            <span className="muted small">→ {rel.cardinality.replaceAll("_", " ")}</span>
            <Button size="small" onClick={check} disabled={!rel.to || rel.match.some((p: string[]) => !p[0] || !p[1])}>
              Check with data
            </Button>
          </div>
          {rel.uses.includes("enrich") && anyNumber && (
            <div className="conflict">
              “Add details, one per row” needs at most one match. With any number of matches, rows would be duplicated — use Qualify or Expand, or say “at most one”.
            </div>
          )}
          {stats && (
            <div className="evidence">
              Observed: <b>{stats.observed_cardinality.replaceAll("_", " ")}</b> · {stats.unmatched_left} of {stats.left_rows} rows have no match (
              {(stats.unmatched_share * 100).toFixed(0)}%) · matches per row min {stats.matches_per_left.min}, avg {stats.matches_per_left.avg}, max{" "}
              {stats.matches_per_left.max}.{" "}
              {stats.observed_cardinality !== rel.cardinality && (
                <Button variant="text" onClick={() => set({ cardinality: stats.observed_cardinality })}>Use observed</Button>
              )}
              <div className="muted small">Observed data is evidence; the expected cardinality you choose is your assertion and becomes a check.</div>
            </div>
          )}
        </div>
        <Field>
          Name
          <input value={rel.label} onChange={(e) => set({ label: e.target.value })} placeholder={`${ds.label} to ${target?.label || "…"}`} />
        </Field>
        <Field>
          Business description
          <textarea value={rel.description} onChange={(e) => set({ description: e.target.value })} rows={2} />
        </Field>
        <Toolbar>
          <Button variant="primary" onClick={save} disabled={!rel.to || !rel.uses.length}>
            Add to change set
          </Button>
          {existing && <Button onClick={remove}>Remove relationship</Button>}
          <Button onClick={onClose}>Cancel</Button>
        </Toolbar>
      </div>
    </Dialog>
  );
}
