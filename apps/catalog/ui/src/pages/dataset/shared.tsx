import { useEffect, useState } from "react";
import { api } from "../../api";
import { useApp, useLoad } from "../../state";
import { fieldColumn, TIME_TYPES } from "../../model";

/** What every dataset tab receives: the saved object, the one page-wide draft, and the page's validation issues. */
export type TabProps = {
  ds: any; d: any; kind: "dataset"; dirty: boolean;
  set: (patch: any) => void; setD: (draft: any) => void; issues: any[] | null;
  /** How many of this dataset's checks have a kept result (`checks` of /api/validate). */
  checks?: any;
  /** Columns of the source table by name, with the type each one reads as. Null while loading. */
  columns: SourceColumns | null;
  /** Open "New dataset of distinct rows" with these fields picked. */
  openDistinct: (fields: string[]) => void;
};

export type SourceColumn = { name: string; type: string; datatype: string | null; pk: boolean };
export type SourceColumns = Record<string, SourceColumn>;

export type KeyCheck = {
  rows: number; source_rows: number; fields: string[]; keys: number | null; repeated: number | null; unique: boolean | null;
  /** Distinct rows across every field, when key values repeat: equal to `keys` when each repeat is an identical copy. */
  identical: number | null; examples: { values: any[]; rows: number }[];
  /** Fields outside the key that tell repeated rows apart; `completes` when adding the field makes the key unique. */
  differences: { field: string; groups: number; completes: boolean }[];
  /** The check read the dataset's first `rows_limit` rows; `truncated` when the dataset has more. */
  rows_limit?: number; truncated?: boolean;
};

/** The source table's columns, from metadata alone (no rows are counted), read again when the table changes. */
export function useSourceColumns(kind: string, ds: any): SourceColumns | null {
  const table = kind === "dataset" ? ds?.source ?? "" : "";
  const [columns] = useLoad<SourceColumn[] | null>(() => table
    ? api.get(`/api/technical/tables/${encodeURIComponent(table)}/columns`).catch(() => [])
    : Promise.resolve(null), [table]);
  return columns ? Object.fromEntries(columns.map(c => [c.name.toLowerCase(), c])) : null;
}

/** The source column a field reads, when it reads one directly. */
export const columnOf = (columns: SourceColumns | null, field: any): SourceColumn | undefined =>
  columns?.[fieldColumn(field)?.toLowerCase() ?? ""];

/** The type a field reads as: its own, or else its source column's. */
export const typeOf = (columns: SourceColumns | null, field: any): { datatype: string | null; detected: boolean } =>
  field.datatype ? { datatype: field.datatype, detected: false } : { datatype: columnOf(columns, field)?.datatype ?? null, detected: true };

/** The dataset with every untyped column field given its source column's type, as saved. */
export function withSourceTypes(d: any, columns: SourceColumns | null): any {
  if (!columns) return d;
  const fields = d.fields.map((f: any) => {
    const datatype = !f.datatype && columnOf(columns, f)?.datatype;
    return datatype ? { ...f, datatype, ...(TIME_TYPES.includes(datatype) && !f.dimension && { dimension: { is_time: true } }) } : f;
  });
  return fields.some((f: any, i: number) => f !== d.fields[i]) ? { ...d, fields } : d;
}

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

/** "A", "A and B", "A, B and C"; past four items, the first three and how many more. */
export function listOf(items: string[], noun = "more field") {
  if (items.length > 4) return `${items.slice(0, 3).join(", ")} and ${count(items.length - 3, noun)}`;
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}
