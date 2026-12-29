import { expect, type APIRequestContext } from "@playwright/test";

/**
 * A synthetic domain big enough to show how the Model view behaves at scale: star schemas whose dimensions are
 * shared between facts, snowflaked dimensions, a chain, unrelated datasets, a wide dataset, a dataset without an
 * identifier, a composite and a many-to-many relationship, a fact with several metrics, a failing dataset and a
 * relationship to another domain. Every field reads a column of the Studio demo's PRODUCER_LICENSES table, so
 * only the dataset built to fail does.
 */
export type LargeModel = {
  domain: string;
  other: string;
  datasets: string[];
  relationships: string[];
  facts: string[];
  wide: string;
  keyless: string;
  failing: string;
  composite: string;
  manyToMany: string;
  isolated: string[];
  labels: Record<string, string>;
};

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const columns = ["PRODUCER_USERID_C", "LIC_JURIS_ID_C", "LIC_STATUS_C", "LIC_TERM_DATE_D", "RENEWAL_DATE_D",
  "TRAN_EFT_DATE_D", "AGENT_AGENCY_LIC_ID_C", "AUDIT"];
const pad = (n: number) => String(n).padStart(2, "0");
const field = (name: string, label: string, column = columns[0]) => ({ name, label, expression: { sql: column } });

export function largeModelPlan(domain = "scale", size = 120) {
  const other = `${domain}_shared`;
  const datasets: any[] = [], relationships: any[] = [], metrics: any[] = [];
  const labels: Record<string, string> = {};
  const dataset = (name: string, label: string, fields: any[], extra: any = {}) => {
    labels[name] = label;
    datasets.push({ name, label, domain, row_meaning: `One ${label.toLowerCase()} row`, connection: "local",
      source: "PRODUCER_LICENSES", primary_key: [fields[0].name], fields, ...extra });
    return name;
  };
  const relate = (from: string, to: string, fromColumns: string[], toColumns: string[], extra: any = {}) => {
    const name = `${from}_to_${to}`;
    relationships.push({ name, label: `${labels[from] ?? from} to ${labels[to] ?? to}`, domain, from, to,
      from_columns: fromColumns, to_columns: toColumns, cardinality: "many_to_one", join_type: "left_outer", ...extra });
    return name;
  };
  const dimension = (name: string, label: string, extraFields: any[] = []) => dataset(name, label, [
    field("key", "Key", columns[0]), field("name", "Name", columns[1]), field("code", "Code", columns[2]),
    field("updated_on", "Updated on", columns[5]), ...extraFields]);

  const factCount = Math.max(2, Math.round(size / 15));
  const dimCount = Math.max(8, Math.round(size * 7 / 12));
  const perFact = 8;
  const dims = Array.from({ length: dimCount }, (_, i) => {
    const snow = i >= factCount * (perFact - 1) + 1;
    return dimension(`${domain}_dim_${pad(i)}`, `Scale dimension ${pad(i)}`, snow ? [] : [field("parent_key", "Parent", columns[6])]);
  });
  const facts = Array.from({ length: factCount }, (_, f) => {
    const used = Array.from({ length: perFact }, (_, k) => (f * (perFact - 1) + k) % dimCount);
    const name = dataset(`${domain}_fact_${pad(f)}`, `Scale fact ${pad(f)}`, [
      field("fact_id", "Fact ID", columns[6]),
      ...used.map(d => field(`dim_${pad(d)}_key`, `Dimension ${pad(d)}`, columns[0])),
      field("amount", "Amount", columns[2]), field("happened_on", "Happened on", columns[3]),
      field("note", "Note", columns[7]),
    ]);
    used.forEach(d => relate(name, dims[d], [`dim_${pad(d)}_key`], ["key"]));
    return name;
  });
  // Dimensions beyond the ones the facts use hang off the first ones (a snowflake).
  const referenced = factCount * (perFact - 1) + 1;
  for (let i = referenced; i < dimCount; i++) relate(dims[i - referenced], dims[i], ["parent_key"], ["key"]);

  const chain = Array.from({ length: 4 }, (_, i) => dataset(`${domain}_chain_${i}`, `Scale chain step ${i}`, [
    field("step_id", "Step ID", columns[6]), field("next_id", "Next step", columns[0]), field("label", "Label", columns[1])]));
  chain.slice(1).forEach((to, i) => relate(chain[i], to, ["next_id"], ["step_id"]));

  const wide = dataset(`${domain}_wide`, "Scale wide dataset", [
    field("wide_id", "Wide ID", columns[6]), field("fact_id", "Fact", columns[6]),
    ...Array.from({ length: 38 }, (_, i) => field(`attribute_${pad(i)}`, `Attribute ${pad(i)}`, columns[i % columns.length]))]);
  relate(wide, facts[0], ["fact_id"], ["fact_id"]);

  const keyless = dataset(`${domain}_audit`, "Scale audit log", [
    field("logged_at", "Logged at", columns[5]), field("actor", "Actor", columns[0]), field("action", "Action", columns[2]),
    field("target", "Target", columns[6]), field("outcome", "Outcome", columns[1]),
    ...Array.from({ length: 7 }, (_, i) => field(`detail_${i}`, `Detail ${i}`, columns[7]))], { primary_key: [] });

  const period = dataset(`${domain}_period`, "Scale period", [
    field("year", "Year", columns[4]), field("month", "Month", columns[5]), field("label", "Label", columns[1])],
    { primary_key: ["year", "month"] });
  const composite = relate(facts[0], period, ["happened_on", "amount"], ["year", "month"]);
  const manyToMany = relate(facts[1], facts[0], ["note"], ["note"], { cardinality: "many_to_many", label: "Shares notes with" });

  const failing = dataset(`${domain}_broken`, "Scale broken dataset", [
    field("broken_id", "Broken ID", "NO_SUCH_COLUMN"), field("value", "Value", columns[1])]);

  for (let i = 0; i < 5; i++) metrics.push({ name: `${facts[0]}_metric_${i}`, label: `Scale metric ${i}`, domain,
    dataset: facts[0], expression: { sql: `COUNT(${facts[0]}.fact_id)` }, datatype: "Integer" });

  const isolated: string[] = [];
  for (let i = 0; datasets.length < size; i++) isolated.push(dimension(`${domain}_lone_${pad(i)}`, `Scale lone ${pad(i)}`));

  // Another domain whose dataset one of ours relates to: it is drawn as shared from that domain.
  const shared = { name: `${other}_owner`, label: "Shared owner", domain: other, row_meaning: "One owner",
    connection: "local", source: "PRODUCER_LICENSES", primary_key: ["owner_id"],
    fields: [field("owner_id", "Owner ID", columns[0]), field("owner_name", "Owner name", columns[1])] };
  labels[shared.name] = shared.label;
  relate(facts[0], shared.name, ["note"], ["owner_id"]);

  return {
    domains: [{ name: domain, label: "Scale" }, { name: other, label: "Scale shared" }],
    datasets: [...datasets, shared], relationships, metrics,
    summary: { domain, other, datasets: datasets.map(d => d.name), relationships: relationships.map(r => r.name), facts,
      wide, keyless, failing, composite, manyToMany, isolated, labels } as LargeModel,
  };
}

/** Creates the large model in a new change set and returns the change set id with a summary of what it holds. */
export async function seedLargeModel(request: APIRequestContext, { domain = "scale", datasets = 120 } = {}) {
  const plan = largeModelPlan(domain, datasets);
  const post = async (path: string, data: any) => {
    const response = await request.post(path, { headers: developer, data });
    expect(response.ok(), await response.text()).toBeTruthy();
    return response.json();
  };
  const { id: cs } = await post("/api/changesets", { title: `Large model ${domain}` });
  const edit = (kind: string, after: any) => post("/api/edit", { kind, cs_id: cs, element_id: after.name, after });
  for (const d of plan.domains) await edit("domain", d);
  for (const d of plan.datasets) await edit("dataset", d);
  for (const r of plan.relationships) await edit("relationship", r);
  for (const m of plan.metrics) await edit("metric", m);
  return { cs, ...plan.summary };
}
