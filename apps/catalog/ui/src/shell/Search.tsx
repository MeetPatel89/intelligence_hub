import { useMemo, useState } from "react";
import { RefLink } from "../components";
import { useApp } from "../state";
import { Badge } from "../ui";
import { Search as SearchIcon } from "../ui/icons";
import { datasetsOf, fieldColumn, kindOf, mappingGroups, synonymsOf } from "../model";

/** Business-language search over the model: labels, aliases, value names, and (for developers) source names. */
export function Search() {
  const { model } = useApp();
  const [q, setQ] = useState("");
  const hits = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!model || needle.length < 2) return [];
    const out: { ref: string; label: string; kind: string; tab?: string }[] = [];
    const has = (...xs: any[]) => xs.flat().some((x) => typeof x === "string" && x.toLowerCase().includes(needle));
    for (const ds of datasetsOf(model)) {
      const kind = kindOf(model, ds.name);
      if (has(ds.label, ds.description, ds.row_meaning, kind === "dataset" ? ds.source : "", synonymsOf(ds)))
        out.push({ ref: `${kind}:${ds.name}`, label: ds.label, kind: kind === "base_query" ? "base query" : "dataset" });
      for (const f of ds.fields)
        if (has(f.label, f.description, synonymsOf(f), fieldColumn(f) || ""))
          out.push({ ref: `${kind}:${ds.name}/fields/${f.name}`, label: `${ds.label} › ${f.label}`, kind: "field" });
    }
    for (const r of Object.values<any>(model.elements.relationship || {}))
      if (has(r.label, r.description, synonymsOf(r))) out.push({ ref: `relationship:${r.name}`, label: r.label, kind: "relationship" });
    for (const v of Object.values<any>(model.elements.value_mapping || {}))
      for (const [label, codes] of mappingGroups(v))
        if (has(v.label, label, codes.map(String), v.values.filter((x: any) => x.label === label).flatMap((x: any) => x.synonyms || [])))
          out.push({ ref: `value_mapping:${v.name}`, label: `${v.label} › ${label} (${codes.join(", ")})`, kind: "value" });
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
