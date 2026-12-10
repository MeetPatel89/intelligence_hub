// Search over the model on the server (GET /api/model/search): no page holds every field to look through.
import { useEffect, useState } from "react";
import { api, qs } from "./api";
import { useApp } from "./state";

export type SearchHit = { ref: string; kind: "dataset" | "field" | "relationship" | "metric" | "value_mapping" | "value"; label: string };
type Options = {
  kinds?: string;            // comma-separated: dataset, field, relationship, metric, value_mapping, value
  domain?: string | null;
  related?: boolean;         // with a domain: also the datasets its relationships reach
  dataset?: string | null;   // one dataset's fields
  prefer?: string | null;    // the domain whose datasets and value mappings come first
  limit?: number;
  min?: number;              // shortest text searched; 0 lists the first of each kind
  cs?: string | null;        // the model searched, when it is not the one on screen
};

/** Elements whose names contain the text, a moment after typing stops. The last results stay while the next
 *  are read; `more` says the limit cut the list. */
export function useModelSearch(text: string, options: Options = {}): { hits: SearchHit[]; more: boolean; loading: boolean } {
  const { csId, model } = useApp();
  const q = text.trim(), active = q.length >= (options.min ?? 0);
  const cs = options.cs === undefined ? csId : options.cs;
  const { kinds, domain, related, dataset, prefer, limit } = options;
  const key = JSON.stringify([q, kinds, domain, related, dataset, prefer, limit, cs, model?.draft_revision]);
  const [found, setFound] = useState<{ key: string; hits: SearchHit[]; more: boolean } | null>(null);
  useEffect(() => {
    if (!active) return;
    let live = true;
    const timer = setTimeout(() => api.get("/api/model/search" + qs({ q, cs, domain, kinds, related: related || undefined, dataset, prefer, limit }))
      .then((r) => live && setFound({ key, ...r }), () => live && setFound({ key, hits: [], more: false })), 200);
    return () => {
      live = false;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, active]);
  return { hits: active ? found?.hits ?? [] : [], more: active && !!found?.more, loading: active && found?.key !== key };
}
