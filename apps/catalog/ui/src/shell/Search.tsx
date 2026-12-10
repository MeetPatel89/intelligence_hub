import { useState } from "react";
import { RefLink } from "../components";
import { useApp } from "../state";
import { Badge } from "../ui";
import { Search as SearchIcon } from "../ui/icons";
import { useModelSearch } from "../search";

/** Business-language search over the model: labels, aliases, value names, and (for developers) source names. */
export function Search() {
  const { model } = useApp();
  const [q, setQ] = useState("");
  const { hits } = useModelSearch(model ? q : "", { min: 2, limit: 10 });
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
