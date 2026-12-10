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
