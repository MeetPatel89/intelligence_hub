// Lookups over the catalog model returned by /api/model (Ossie-aligned catalog/v2 objects).
// Datasets and base queries share one namespace; relationships are top-level with `from` as the many side.

export type Model = { version: number; elements: Record<string, Record<string, any>>; drafted?: string[] };

export const TABULAR = ["dataset", "base_query"] as const;

export function datasetsOf(model: Model | null | undefined, domain?: string | null): any[] {
  if (!model) return [];
  return TABULAR.flatMap((k) => Object.values<any>(model.elements[k] || {})).filter((d) => !domain || d.domain === domain);
}

export function datasetOf(model: Model | null | undefined, name: string | null | undefined): any | null {
  if (!model || !name) return null;
  return model.elements.dataset?.[name] || model.elements.base_query?.[name] || null;
}

export function kindOf(model: Model | null | undefined, name: string): "dataset" | "base_query" {
  return model?.elements.base_query?.[name] ? "base_query" : "dataset";
}

export function refOf(model: Model | null | undefined, name: string, field?: string): string {
  return `${kindOf(model, name)}:${name}` + (field ? `/fields/${field}` : "");
}

export function relationshipsOf(model: Model | null | undefined, name: string): { rel: any; other: string; pairs: [string, string][] }[] {
  if (!model) return [];
  return Object.values<any>(model.elements.relationship || {})
    .filter((r) => r.from === name || r.to === name)
    .map((r) => {
      const pairs = r.from_columns.map((c: string, i: number) => [c, r.to_columns[i]] as [string, string]);
      return r.from === name ? { rel: r, other: r.to, pairs } : { rel: r, other: r.from, pairs: pairs.map(([a, b]: [string, string]) => [b, a] as [string, string]) };
    });
}

const SIMPLE = /^[A-Za-z_][A-Za-z0-9_]*$/;
const QUOTED = /^"((?:[^"]|"")+)"$/;

/** The source column a field reads unchanged, or null for a calculated field. */
export function fieldColumn(field: any): string | null {
  const sql = field?.expression?.sql?.trim();
  if (!sql) return null;
  if (SIMPLE.test(sql)) return sql;
  const quoted = QUOTED.exec(sql);
  return quoted ? quoted[1].replaceAll('""', '"') : null;
}

export function columnExpression(column: string): { sql: string } {
  return { sql: SIMPLE.test(column) ? column : `"${column.replaceAll('"', '""')}"` };
}

/** The expression text a person reads: the portable SQL, else the first dialect variant. */
export function expressionText(expression: any): string {
  return expression?.sql || expression?.dialects?.[0]?.expression || "";
}

/** label -> stored codes, in first-seen order. A label stands for every code that carries it. */
export function mappingGroups(mapping: any): [string, any[]][] {
  const out = new Map<string, any[]>();
  for (const v of mapping?.values || []) out.set(v.label, [...(out.get(v.label) || []), v.value]);
  return [...out.entries()];
}

export function synonymsOf(body: any): string[] {
  return body?.ai_context?.synonyms || [];
}
