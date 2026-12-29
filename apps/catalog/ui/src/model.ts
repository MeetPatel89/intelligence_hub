// Lookups over the catalog model returned by /api/model (Ossie-aligned catalog/v2 objects).
// A dataset is the only row source; relationships are top-level with `from` as the many side.

// /api/model is an index: it lists every element, but a dataset comes without its `fields` and a value mapping
// without its `values`. `summary` has their counts; the whole element is read with useWhole (state.tsx).
export type Model = { version: number; elements: Record<string, Record<string, any>>; drafted?: string[];
  summary?: Record<string, Record<string, any>> };

/** The part of a kind that the index leaves out. */
export const LEFT_OUT: Record<string, string> = { dataset: "fields", value_mapping: "values" };

/** True when `body` is all of the element, not the index's entry for it. */
export function isWhole(kind: string, body: any): boolean {
  return !!body && (!LEFT_OUT[kind] || body[LEFT_OUT[kind]] !== undefined);
}

/** How many fields a dataset has, from the whole body or from the index. */
export function fieldCount(model: Model | null | undefined, ds: any): number {
  return ds?.fields ? ds.fields.length : model?.summary?.dataset?.[ds?.name]?.field_count ?? 0;
}

/** How many values a value mapping has, from the whole body or from the index. */
export function valueCount(model: Model | null | undefined, mapping: any): number {
  return mapping?.values ? mapping.values.length : model?.summary?.value_mapping?.[mapping?.name]?.value_count ?? 0;
}

export function datasetsOf(model: Model | null | undefined, domain?: string | null): any[] {
  if (!model) return [];
  return Object.values<any>(model.elements.dataset || {}).filter((d) => !domain || d.domain === domain);
}

export function datasetOf(model: Model | null | undefined, name: string | null | undefined): any | null {
  if (!model || !name) return null;
  return model.elements.dataset?.[name] || null;
}

export function refOf(_model: Model | null | undefined, name: string, field?: string): string {
  return `dataset:${name}` + (field ? `/fields/${field}` : "");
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

/** The two datasets and the fields a relationship matches, the same whichever side is `from`. */
function joinSignature(from: string, to: string, pairs: [string, string][]): string {
  const flip = to < from;
  const oriented = flip ? pairs.map(([a, b]) => `${b}=${a}`) : pairs.map(([a, b]) => `${a}=${b}`);
  return `${flip ? to : from}|${flip ? from : to}|${[...new Set(oriented)].sort().join("&")}`;
}

/** The relationship that matches field pairs [(field of a, field of b)], whichever side it calls `from`. */
export function relationshipJoining(model: Model | null | undefined, a: string, b: string, pairs: [string, string][], exclude?: string): any | null {
  const wanted = joinSignature(a, b, pairs);
  return Object.values<any>(model?.elements.relationship || {}).find((r) => r.name !== exclude &&
    joinSignature(r.from, r.to, r.from_columns.map((c: string, i: number) => [c, r.to_columns[i]] as [string, string])) === wanted) || null;
}

/** Relationships a lookup field may follow (`models.MAX_LOOKUP_STEPS`). */
export const MAX_LOOKUP_STEPS = 3;

/** True for a field that reads a related dataset's field instead of an expression over its own row. */
export const isLookup = (field: any): boolean => !!field?.lookup;

/** Whether following `rel` from `base` reaches at most one row: many-to-one from that side, or one-to-one. */
export function keepsGrain(rel: any, base: string): boolean {
  return rel.cardinality === "one_to_one" || (rel.cardinality === "many_to_one" && rel.from === base);
}

/** A way from a dataset to another along relationships that each reach one row: what a lookup field can follow. */
export type LookupPath = { via: string[]; datasets: string[]; end: string; label: string };

/** The paths a lookup field of `dataset` can follow, the shortest first: up to three relationships, no dataset twice. */
export function lookupPaths(model: Model | null | undefined, dataset: string, limit = 60): LookupPath[] {
  let frontier: { via: string[]; datasets: string[] }[] = [{ via: [], datasets: [dataset] }];
  const found: { via: string[]; datasets: string[] }[] = [];
  for (let step = 0; step < MAX_LOOKUP_STEPS && found.length < limit; step++) {
    const grown: { via: string[]; datasets: string[] }[] = [];
    for (const path of frontier) {
      const at = path.datasets[path.datasets.length - 1];
      for (const { rel, other } of relationshipsOf(model, at)) {
        if (path.datasets.includes(other) || !datasetOf(model, other) || !keepsGrain(rel, at)) continue;
        grown.push({ via: [...path.via, rel.name], datasets: [...path.datasets, other] });
      }
    }
    found.push(...grown);
    frontier = grown;
  }
  const name = (p: { datasets: string[] }) => p.datasets.slice(1).map(d => datasetOf(model, d)?.label || d).join(" › ");
  const names = found.map(name);
  return found.slice(0, limit).map((p, i) => ({
    ...p, end: p.datasets[p.datasets.length - 1],
    // Two relationships to one dataset are told apart by their names.
    label: names.filter(n => n === names[i]).length > 1
      ? `${names[i]} (${p.via.map(v => model?.elements.relationship?.[v]?.label || v).join(", ")})` : names[i],
  }));
}

/** The dataset a lookup ends at, or null when one of its relationships is missing or does not connect. */
export function lookupEnd(model: Model | null | undefined, dataset: string, lookup: any): string | null {
  let at = dataset;
  for (const name of lookup?.via || []) {
    const rel = model?.elements.relationship?.[name];
    if (!rel || (rel.from !== at && rel.to !== at)) return null;
    at = rel.from === at ? rel.to : rel.from;
  }
  return at;
}

/** Why a lookup cannot be followed, in a sentence, or "" when it can (the field it reads is checked on the server). */
export function lookupProblem(model: Model | null | undefined, dataset: string, lookup: any): string {
  let at = dataset;
  const label = (name: string) => datasetOf(model, name)?.label || name;
  for (const name of lookup?.via || []) {
    const rel = model?.elements.relationship?.[name];
    if (!rel) return `Relationship ${name} is not in this change set.`;
    if (rel.from !== at && rel.to !== at) return `Relationship “${rel.label}” does not start at ${label(at)}.`;
    if (!keepsGrain(rel, at)) return `“${rel.label}” can match several rows for one ${label(at)} row. A lookup needs it many-to-one from ${label(at)}.`;
    at = rel.from === at ? rel.to : rel.from;
  }
  return "";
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

export const DATATYPES = ["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz", "Opaque"];
export const TIME_TYPES = ["Date", "Time", "DateTime", "DateTimeTz"];

/** The body with these synonyms in its ai_context (dropping an ai_context that ends up empty). */
export function withSynonyms(body: any, synonyms: string[]): any {
  const ai = { ...(body.ai_context || {}), synonyms };
  return { ...body, ai_context: synonyms.length || ai.instructions || ai.examples?.length ? ai : null };
}

/** Set the agent instructions in a body's AI context; an empty context becomes null, as with synonyms. */
export function withAi(body: any, instructions: string): any {
  const ai = { ...(body.ai_context || {}), instructions };
  return { ...body, ai_context: instructions || ai.synonyms?.length || ai.examples?.length ? ai : null };
}

/** A catalog name from free text: lower case letters, digits and underscores. */
export function slug(text: string): string {
  return text.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").replace(/^(\d)/, "_$1") || "item";
}

/** `base`, or `base_2`, `base_3`… when that name is taken. */
export function freeName(base: string, taken: (name: string) => boolean): string {
  let name = base;
  for (let i = 2; taken(name); i++) name = `${base}_${i}`;
  return name;
}

/** The body a new object of this type starts from, before the author fills it in. */
export function initialObject(type: string, name: string, domain: string, dialect: string): any {
  const id = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if(type==="domain") return {name:id,label:name,description:"",owners:{business:[],developer:[],reviewer:[]},identifier_default:null};
  if(type==="value_mapping") return {name:id,domain,label:name,description:"",values:[]};
  if(type==="verified_query") return {name:id,domain,question:name,questions:[],sql:"",dialect,parameters:[],status:"draft"};
  if(type==="concept") return {name:id,domain,label:name,description:"",category:"concept",bindings:[]};
  return {name:id,domain,label:name,description:"",dataset:null,expression:{sql:"COUNT(*)"},datatype:"Integer"};
}
