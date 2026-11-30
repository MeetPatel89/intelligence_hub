import { useEffect, useState } from "react";
import { api } from "../../api";
import { useApp } from "../../state";

/** What every dataset tab receives: the saved object, the one page-wide draft, and the page's validation issues. */
export type TabProps = {
  ds: any; d: any; kind: "dataset" | "base_query"; dirty: boolean;
  set: (patch: any) => void; setD: (draft: any) => void; issues: any[] | null;
};

export type KeyCheck = { rows: number; fields: string[]; keys: number | null; repeated: number | null; unique: boolean | null };

/** Rows of a draft dataset and how many share their values of `fields`, re-checked shortly after the draft settles. */
export function useKeyCheck(kind: string, body: any, fields: string[], enabled = true) {
  const { csId } = useApp();
  const key = JSON.stringify([kind, body, fields]);
  const [state, setState] = useState<{ result?: KeyCheck; error?: string; loading: boolean }>({ loading: enabled });
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    setState(s => ({ ...s, loading: true }));
    const timer = setTimeout(() => {
      api.post("/api/technical/key_check", { body, kind, fields, cs_id: csId })
        .then(result => { if (live) setState({ result, loading: false }); })
        .catch(e => { if (live) setState({ error: e.message, loading: false }); });
    }, 400);
    return () => { live = false; clearTimeout(timer); };
  }, [key, csId, enabled]);
  return state;
}

export const count = (n: number, one: string, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
