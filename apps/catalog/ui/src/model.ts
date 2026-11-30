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

export const DATATYPES = ["String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime", "DateTimeTz", "Opaque"];
export const TIME_TYPES = ["Date", "Time", "DateTime", "DateTimeTz"];

/** The body with these synonyms in its ai_context (dropping an ai_context that ends up empty). */
export function withSynonyms(body: any, synonyms: string[]): any {
  const ai = { ...(body.ai_context || {}), synonyms };
  return { ...body, ai_context: synonyms.length || ai.instructions || ai.examples?.length ? ai : null };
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
  if(type==="base_query") return {name:id,domain,label:name,description:"",row_meaning:"",source:"",dialect,
    primary_key:[],unique_keys:[],fields:[],settings:{default_columns:[]}};
  return {name:id,domain,label:name,description:"",dataset:null,expression:{sql:"COUNT(*)"},datatype:"Integer"};
}
