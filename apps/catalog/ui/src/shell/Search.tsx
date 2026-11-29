import { useMemo, useState } from "react";
import { RefLink } from "../components";
import { useApp } from "../state";
import { Badge } from "../ui";
import { Search as SearchIcon } from "../ui/icons";

/** Business-language search over the model: labels, aliases, value names, and (for developers) source names. */
export function Search() {
  const { model } = useApp();
  const [q, setQ] = useState("");
  const hits = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!model || needle.length < 2) return [];
    const out: { ref: string; label: string; kind: string; tab?: string }[] = [];
    const has = (...xs: any[]) => xs.flat().some((x) => typeof x === "string" && x.toLowerCase().includes(needle));
    for (const ds of Object.values<any>(model.elements.dataset)) {
      if (has(ds.label, ds.description, ds.row_meaning, ds.source?.table)) out.push({ ref: `dataset:${ds.id}`, label: ds.label, kind: "dataset" });
      for (const f of ds.fields)
        if (has(f.label, f.description, f.aliases, f.source)) out.push({ ref: `dataset:${ds.id}/fields/${f.id}`, label: `${ds.label} › ${f.label}`, kind: "field" });
      for (const r of ds.relationships)
        if (has(r.label, r.description)) out.push({ ref: `dataset:${ds.id}/relationships/${r.id}`, label: `${ds.label} › ${r.label}`, kind: "relationship" });
    }
    for (const v of Object.values<any>(model.elements.vocabulary))
      for (const val of v.values)
        if (has(v.label, val.label, val.aliases, val.literals)) out.push({ ref: `vocabulary:${v.id}`, label: `${v.label} › ${val.label} (${val.literals.join(", ")})`, kind: "value" });
    return out.slice(0, 10);
  }, [q, model]);
  return (
    <div className="search" onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setQ("");
    }} onKeyDown={event => {
      if (event.key === "Escape") {
        event.currentTarget.querySelector("input")?.focus();
        setQ("");
      }
    }}>
      <SearchIcon aria-hidden="true" />
      <input type="search" aria-label="Search datasets, fields, values" value={q} onChange={event => setQ(event.target.value)}
        placeholder="Search datasets, fields, values…" />
      {hits.length > 0 && <ul className="search-results">
        {hits.map(h => <li key={h.ref + h.label}>
          <RefLink targetRef={h.ref} onClick={() => setQ("")}>
            <Badge>{h.kind}</Badge> {h.label}
          </RefLink>
        </li>)}
      </ul>}
    </div>
  );
}
