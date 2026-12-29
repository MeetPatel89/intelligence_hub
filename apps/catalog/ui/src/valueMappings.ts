// Value mappings created from the values a field actually holds.
import { api } from "./api";
import { freeName, slug, type Model } from "./model";

export type Profile = { column: string; rows: number; nulls: number; distinct: number; top_values: { value: any; count: number }[] };

/** Ask for a field's values: from the saved dataset when it is unchanged, otherwise from the draft body. */
export function profileField(model: Model, kind: string, draft: any, field: string, csId: string | null, top = 200): Promise<Profile> {
  const saved = model.elements[kind]?.[draft.name];
  // Only a saved dataset read whole can be compared; otherwise the draft itself is profiled.
  const source = (body: any) => { const f = body.fields.find((x: any) => x.name === field); return JSON.stringify([f?.expression, f?.lookup]); };
  const same = saved?.fields && source(saved) === source(draft)
    && JSON.stringify(saved.filter ?? null) === JSON.stringify(draft.filter ?? null) && !!saved.distinct === !!draft.distinct;
  return api.post("/api/technical/profile", same
    ? { dataset: draft.name, column: field, cs_id: csId, top }
    : { body: draft, kind, column: field, cs_id: csId, top });
}

/** A new value mapping whose codes are the field's values in the data, each labelled with itself for now. */
export function mappingFromProfile(model: Model, dataset: any, field: any, profile: Profile): any {
  const name = freeName(slug(`${dataset.name}_${field.name}`), n => !!model.elements.value_mapping?.[n]);
  return {
    name, domain: dataset.domain, label: `${dataset.label} ${field.label.toLowerCase()}`, description: "",
    values: profile.top_values.filter(v => v.value !== null && v.value !== "")
      .map(v => ({ value: v.value, label: String(v.value), description: "", synonyms: [] })),
  };
}

/** Codes seen in the data that the mapping does not list, with their row counts. */
export function unmappedValues(mapping: any, profile: Profile | null): { value: any; count: number }[] {
  if (!mapping || !profile) return [];
  const known = new Set((mapping.values || []).map((v: any) => String(v.value)));
  return profile.top_values.filter(v => v.value !== null && v.value !== "" && !known.has(String(v.value)));
}

export const LONG_LIST = 50;
