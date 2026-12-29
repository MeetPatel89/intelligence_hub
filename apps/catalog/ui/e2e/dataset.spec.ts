import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS; // set to a directory to keep screenshots of each state

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function shot(page: Page, name: string) {
  if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true, style: ".toasts { display: none }" });
}

test("Ask assistant selects a relationship for the next message and preserves the conversation", async ({ page, request }) => {
  const domain = "relationship_context";
  const post = async (path: string, data: object) => json(await request.post(path, { headers: developer, data }));
  const { id: cs } = await post("/api/changesets", { title: "Relationship context" });
  await post("/api/edit", { kind: "domain", element_id: domain, cs_id: cs, after: { name: domain, label: "Licenses" } });
  const publish = async (table: string) => (await post("/api/technical/publish", { table, cs_id: cs, domain })).dataset_id;
  const licenses = await publish("PRODUCER_LICENSES");
  const relate = (name: string, label: string, from: string, to: string, field: string) =>
    post("/api/edit", { kind: "relationship", element_id: name, cs_id: cs, after: {
      name, label, domain, from, to, from_columns: [field], to_columns: [field], cardinality: "many_to_one", join_type: "left_outer",
    } });
  const first = "Producer Licenses to Producer Key", second = "Producer Loa to Producer Licenses";
  await relate("licenses_to_key", first, licenses, await publish("PRODUCER_KEY"), "producer_userid_c");
  await relate("loa_to_licenses", second, await publish("PRODUCER_LOA"), licenses, "agent_agency_lic_id_c");
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const sent: any[] = [];
  page.on("request", req => {
    if (req.method() === "POST" && req.url().includes("/api/assistant")) sent.push(req.postDataJSON());
  });
  const path = `/#/datasets/${licenses}?tab=Relationships`;
  await page.goto(path);
  const main = page.getByRole("main");
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  const box = panel.getByRole("textbox", { name: "Message to assistant" });
  const thread = panel.getByRole("log");
  const row = (label: string) => main.getByRole("group", { name: label, exact: true });
  const ask = (label: string) => row(label).getByRole("button", { name: `Ask assistant about ${label}` });
  await main.getByText(first, { exact: true }).click();
  await expect(panel).toBeHidden();
  await expect(main.getByText("Selected for assistant")).toHaveCount(0);
  await ask(first).press("Enter");
  await expect(box).toBeFocused();
  await expect(box).toHaveAccessibleDescription("Relationship for your next message " + first);
  await expect(row(first)).toContainText("Selected for assistant");
  await expect(thread).toContainText("Ask how these datasets join");
  expect(sent).toEqual([]);
  await shot(page, "relationship-selected");
  expect((await new AxeBuilder({ page }).include(".relationship-row").include("#catalog-side-panel").analyze()).violations).toEqual([]);

  await panel.getByRole("button", { name: "Explain this relationship" }).click();
  await expect(thread).toContainText(first);
  expect(sent[0]).toMatchObject({ selection: { kind: "relationship", id: "licenses_to_key", domain }, cs_id: cs });
  await box.fill("Which fields match?");
  await panel.getByRole("button", { name: "Close side panel" }).click();
  await expect(row(first)).toContainText("Selected for assistant");
  await ask(second).click();
  await expect(main.getByText("Selected for assistant")).toHaveCount(1);
  await expect(row(second)).toContainText("Selected for assistant");
  await expect(box).toHaveAccessibleDescription("Relationship for your next message " + second);
  await expect(box).toHaveValue("Which fields match?");
  await expect(thread).toContainText(first);
  expect(sent).toHaveLength(1);
  await box.press("Enter");
  await expect(thread).toContainText(second);
  expect(sent[1]).toMatchObject({ session: sent[0].session, turn: "2", selection: { kind: "relationship", id: "loa_to_licenses" } });
  await row(first).getByRole("button", { name: "Edit" }).click();
  await expect(page.getByRole("dialog", { name: "Relationship: " + first })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(row(second)).toContainText("Selected for assistant");

  // Studio owns its query and object context. Viewers have no modeling assistant.
  await page.goto(`/#/studio/object/${encodeURIComponent("dataset:" + licenses)}?cs=${cs}&tab=Relationships`);
  await expect(row(first)).toBeVisible();
  await expect(ask(first)).toHaveCount(0);
  await page.getByLabel("Persona").selectOption("m.chen");
  await page.goto(path);
  await expect(row(first)).toBeVisible();
  await expect(ask(first)).toHaveCount(0);
});

test("author a dataset: one draft across tabs, live key check, value mapping from data, distinct rows", async ({ page, request }) => {
  const domain = "dataset_authoring";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Dataset authoring" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Dataset authoring" } } }));
  const { dataset_id: id } = await json(await request.post("/api/technical/publish", { headers: developer,
    data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  // The model is read as an index; a dataset's fields and a mapping's values come with the whole element.
  const model = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements;
  const whole = async (kind: string, name: string) => (await json(await request.get(`/api/model/${kind}/${name}`, { params: { cs } }))).body;
  const fields = (await whole("dataset", id)).fields;
  // A dataset from before types were recorded: its fields read their types from the source columns.
  await json(await request.post("/api/edit", { headers: developer, data: { kind: "dataset", cs_id: cs, element_id: id,
    after: { ...(await whole("dataset", id)), fields: fields.map(({ datatype: _t, dimension: _d, ...f }: any) => f) } } }));
  const label = (column: string) => fields.find((f: any) => f.expression.sql === column).label;
  const name = (column: string) => fields.find((f: any) => f.expression.sql === column).name;
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 1000 });

  // An edit on Overview survives a visit to another tab: the page keeps one draft and one save bar.
  await page.goto(`/#/datasets/${id}`);
  await page.getByLabel("One row is…").fill("One license status period of a producer in a state");
  await page.getByLabel("AI context", { exact: true }).fill("Use for questions about license status history");
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Fields/ }).click();
  await expect(page.getByText("Unsaved edits to")).toBeVisible();
  await page.getByRole("group", { name: "Field details" }).getByRole("button", { name: "Technical" }).click();
  await expect(page.getByRole("list", { name: "Fields" })).toContainText(`${name("AUDIT")} · String · AUDIT`);
  await expect(page.getByRole("list", { name: "Fields" })).not.toContainText("type not set");
  await page.getByRole("group", { name: "Field details" }).getByRole("button", { name: "Business" }).click();
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Overview/ }).click();
  await expect(page.getByLabel("One row is…")).toHaveValue("One license status period of a producer in a state");

  // The key is checked against the draft as it is picked.
  const keyFields = page.getByRole("group", { name: "Key fields" });
  const verdict = page.getByRole("status", { name: "Key check" });
  await keyFields.getByRole("combobox").selectOption(name("PRODUCER_USERID_C"));
  await expect(verdict).toContainText(`2 values of ${label("PRODUCER_USERID_C")} appear on more than one row`);
  await expect(verdict).toContainText("Those rows differ in ");
  await expect(verdict.getByRole("table", { name: "Most repeated key values" })).toContainText("A3225170");
  await keyFields.getByRole("combobox").selectOption(name("AUDIT"));
  await expect(verdict).toContainText("1 combination of these 2 fields appears on more than one row");
  await keyFields.getByRole("combobox").selectOption(name("AGENT_AGENCY_LIC_ID_C"));
  await expect(verdict).toContainText("Each of the 6 rows has its own combination of these 3 fields. One row per key.");
  await shot(page, "overview");
  for (const column of ["AGENT_AGENCY_LIC_ID_C", "AUDIT", "PRODUCER_USERID_C"])
    await keyFields.getByRole("button", { name: `Remove ${label(column)}` }).click();
  await expect(verdict).toContainText("No key yet.");
  await page.getByRole("button", { name: "Save to change set" }).click();
  await expect(page.getByText("Unsaved edits to")).toBeHidden();
  const saved = await whole("dataset", id);
  expect(saved.row_meaning).toBe("One license status period of a producer in a state");
  expect(saved.ai_context.instructions).toBe("Use for questions about license status history");
  // Saving records the types the page showed as read from the source.
  expect(saved.fields.map((f: any) => f.datatype)).toEqual(fields.map(() => "String"));

  // A value mapping is created from the codes the field holds, then labelled and attached.
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Fields/ }).click();
  const status = label("LIC_STATUS_C");
  await page.getByRole("list", { name: "Fields" }).getByRole("button", { name: new RegExp(`^${status}`) }).click();
  const panel = page.getByRole("region", { name: `Field ${status}` });
  await expect(panel.getByRole("list", { name: `Most common values of ${status}` })).toContainText("7010");
  await expect(panel.getByLabel(`AI context for ${status}`)).toHaveValue("");
  await panel.getByRole("button", { name: "Create from this field's values" }).click();
  await panel.getByLabel("Business label for 7011").fill("Terminated");
  await panel.getByRole("group", { name: "Synonyms for 7011" }).getByRole("textbox").fill("ended,");
  await shot(page, "fields");
  await panel.getByRole("button", { name: "Save mapping" }).click();
  await expect(panel.getByRole("button", { name: "Save mapping" })).toBeHidden();
  await page.getByRole("button", { name: "Save to change set" }).click();
  await expect(page.getByText("Unsaved edits to")).toBeHidden();
  if (shots) await panel.getByRole("list", { name: `Most common values of ${status}` }).locator("..").screenshot({ path: `${shots}/in-the-data.png`, style: ".toasts { display: none }" });
  const mapping = (await whole("dataset", id)).fields.find((f: any) => f.name === name("LIC_STATUS_C")).value_mapping;
  const codes = (await whole("value_mapping", mapping)).values;
  expect(codes.map((v: any) => v.value).sort()).toEqual(["7010", "7011", "7013"]);
  expect(codes.find((v: any) => v.value === "7011")).toMatchObject({ label: "Terminated", synonyms: ["ended"] });

  // The Values tab lists it with rows per code; another field can be mapped from there.
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Values/ }).click();
  const statusValues = page.getByRole("region", { name: `Values of ${status}` });
  await expect(statusValues.getByLabel("Business label for 7011")).toHaveValue("Terminated");
  await expect(statusValues.getByRole("row").filter({ has: page.getByLabel("Business label for 7011") })).toContainText("3");
  await page.getByLabel("Field to map").selectOption(name("LIC_JURIS_ID_C"));
  await page.getByRole("button", { name: "Create from this field's values" }).click();
  await expect(page.getByRole("region", { name: `Values of ${label("LIC_JURIS_ID_C")}` }).getByLabel("Business label for GA")).toHaveValue("GA");
  await shot(page, "values");
  await page.getByRole("button", { name: "Discard" }).click();

  // Six fields name the business grain, but the source repeats them. With the other fields gone, the repeats are
  // identical copies and can be counted once in place.
  const grain = ["PRODUCER_USERID_C", "LIC_JURIS_ID_C", "LIC_STATUS_C", "LIC_TERM_DATE_D", "RENEWAL_DATE_D", "TRAN_EFT_DATE_D"];
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Fields/ }).click();
  for (const column of ["AGENT_AGENCY_LIC_ID_C", "AUDIT"]) {
    await page.getByRole("list", { name: "Fields" }).getByRole("button", { name: new RegExp(`^${label(column)}`) }).click();
    await page.getByRole("button", { name: "Remove field" }).click();
  }
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Overview/ }).click();
  for (const column of grain) await keyFields.getByRole("combobox").selectOption(name(column));
  await expect(verdict).toContainText("Those rows are identical copies of each other.");
  await shot(page, "grain-copies");
  await verdict.getByRole("button", { name: "Count identical rows once" }).click();
  await expect(verdict).toContainText("Each of the 3 rows has its own combination of these 6 fields.");
  await expect(page.getByText("6 source rows → 3 rows")).toBeVisible();
  await page.getByRole("button", { name: "Count every source row" }).click();
  await expect(verdict).toContainText("Those rows are identical copies of each other.");
  await page.getByRole("button", { name: "Discard" }).click();

  // With every field kept, the rows sharing those six values differ elsewhere: the fix is a second dataset with one row
  // per combination, the business grain, without SQL.
  for (const column of grain) await keyFields.getByRole("combobox").selectOption(name(column));
  await expect(verdict).toContainText(`Those rows differ in ${label("AUDIT")} and ${label("AGENT_AGENCY_LIC_ID_C")}.`);
  await shot(page, "grain-differ");
  await verdict.getByRole("button", { name: "New dataset, one row per combination…" }).click();
  const dialog = page.getByRole("dialog", { name: "New dataset of distinct rows" });
  await expect(dialog.getByRole("group", { name: "Grain fields" }).getByRole("listitem")).toHaveCount(grain.length);
  await dialog.getByLabel("Name", { exact: true }).fill("License status periods");
  await dialog.getByLabel("One row is…").fill("One status period of a producer's license in a state");
  await expect(dialog.getByRole("status", { name: "Rows" })).toHaveText("6 source rows → 3 rows");
  // The dataset it came from is described as the records behind the new grain, keyed by the field that tells the
  // repeats apart, and linked to the new dataset.
  const parent = dialog.getByRole("group", { name: "Also update Producer Licenses" });
  await expect(parent).toContainText(`differ in ${label("AUDIT")} and ${label("AGENT_AGENCY_LIC_ID_C")}`);
  await expect(parent.getByLabel("New name")).toHaveValue("Producer Licenses (records)");
  await expect(parent.getByRole("group", { name: "Key fields of the records" }).getByRole("listitem")).toHaveCount(grain.length + 1);
  await expect(parent.getByRole("status", { name: "Records key check" })).toHaveText("One row per key.");
  await shot(page, "distinct");
  await dialog.getByRole("button", { name: "Create and update" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "License status periods" })).toBeVisible();
  await expect(page.getByText("Distinct rows", { exact: true })).toBeVisible();
  await expect(page.getByRole("status", { name: "Key check" })).toContainText("Each of the 3 rows has its own combination of these 6 fields.");
  const elements = await model();
  expect(elements.dataset.license_status_periods).toMatchObject({ distinct: true, primary_key: grain.map(name), source: "PRODUCER_LICENSES" });
  const answer = await json(await request.post("/api/ask", { headers: developer, data: { cs_id: cs,
    query: { type: "rows", dataset: "license_status_periods", count: {} } } }));
  expect(answer.rows).toEqual([[3]]);
  const records = elements.dataset[id];
  expect(records.label).toBe("Producer Licenses (records)");
  expect(records.primary_key.slice(0, grain.length)).toEqual(grain.map(name));
  expect(records.description).toContain("To count each status period of a producer's license in a state once, use License status periods.");
  expect(elements.relationship[`${id}_to_license_status_periods`]).toMatchObject({ from: id, to: "license_status_periods",
    from_columns: grain.map(name), to_columns: grain.map(name), cardinality: "many_to_one" });

  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto(`/#/datasets/${id}?tab=Fields`);
  await expect(page.getByRole("list", { name: "Fields" })).toBeVisible();
  await shot(page, "fields-390");
  expect(errors).toEqual([]);
});

test("a lookup field reads a related dataset's field, and only along a relationship that reaches one row", async ({ page, request }) => {
  const domain = "lookup_fields";
  const post = async (path: string, data: object) => json(await request.post(path, { headers: developer, data }));
  const { id: cs } = await post("/api/changesets", { title: "Lookup fields" });
  await post("/api/edit", { kind: "domain", element_id: domain, cs_id: cs, after: { name: domain, label: "Lookup fields" } });
  const publish = async (table: string) => (await post("/api/technical/publish", { table, cs_id: cs, domain })).dataset_id;
  const loa = await publish("PRODUCER_LOA"), licenses = await publish("PRODUCER_LICENSES");
  const whole = async (kind: string, name: string) => (await json(await request.get(`/api/model/${kind}/${name}`, { params: { cs } }))).body;
  await post("/api/edit", { kind: "relationship", element_id: "loa_license", cs_id: cs, after: {
    name: "loa_license", label: "LOA of license", domain, from: loa, to: licenses, from_columns: ["agent_agency_lic_id_c"],
    to_columns: ["agent_agency_lic_id_c"], cardinality: "many_to_one", join_type: "left_outer" } });
  const license = await whole("dataset", licenses);
  const state = license.fields.find((f: any) => f.expression.sql === "LIC_JURIS_ID_C");
  const label = `${license.label} › ${state.label}`;
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));

  // A license has many LOAs: from its side the relationship reaches several rows, so there is nothing to look up.
  await page.goto(`/#/datasets/${licenses}?tab=Fields`);
  await page.getByRole("button", { name: "+ Lookup field" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a lookup field" });
  await expect(dialog).toContainText(`No relationship from ${license.label} reaches one row of another dataset yet`);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  // From the LOA it reaches one license: pick the dataset, then the field to read.
  await page.goto(`/#/datasets/${loa}?tab=Fields`);
  await page.getByRole("button", { name: "+ Lookup field" }).click();
  await expect(dialog.getByLabel("Look up from")).toHaveValue("loa_license");
  await expect(dialog.getByLabel("Look up from")).toHaveAccessibleDescription("Follows LOA of license.");
  await expect(dialog.getByRole("button", { name: "Add lookup field" })).toBeDisabled();
  await dialog.getByLabel("Field to read").selectOption(state.name);
  await expect(dialog.getByRole("status")).toContainText(`${state.label} of ${license.label}, as String`);
  await shot(page, "lookup-dialog");
  expect((await new AxeBuilder({ page }).include("dialog").analyze()).violations).toEqual([]);
  await dialog.getByRole("button", { name: "Add lookup field" }).click();

  // The new field is selected: where it reads from, and the values it holds, read through the join.
  const panel = page.getByRole("region", { name: `Field ${label}` });
  await expect(panel).toContainText(`${state.label} of ${license.label}, following LOA of license.`);
  await expect(panel.getByLabel("Expression")).toHaveCount(0);
  await expect(panel.getByLabel("Source column")).toHaveCount(0);
  const answer = await post("/api/ask", { cs_id: cs, query: { dataset: loa, columns: ["prompt_bus_code"], include: [
    { relationship: "loa_license", columns: [state.name] }] } });
  const expected = String(answer.rows[0][1]);
  await expect(panel.getByRole("list", { name: `Most common values of ${label}` })).toContainText(expected);
  const row = page.getByRole("list", { name: "Fields" }).getByRole("button", { name: new RegExp(`^${label}`) });
  await expect(row).toContainText("lookup");
  await page.getByRole("group", { name: "Field details" }).getByRole("button", { name: "Technical" }).click();
  await expect(row).toContainText(`String · from ${licenses}.${state.name}`);
  await page.getByRole("group", { name: "Field details" }).getByRole("button", { name: "Business" }).click();
  await shot(page, "lookup-field");
  expect((await new AxeBuilder({ page }).include(".field-browser").analyze()).violations).toEqual([]);

  // Saved, it is a field with a lookup and no expression, and a question can filter by it.
  await page.getByRole("button", { name: "Save to change set" }).click();
  await expect(page.getByText("Unsaved edits to")).toBeHidden();
  const saved = (await whole("dataset", loa)).fields.at(-1);
  expect(saved).toMatchObject({ label, datatype: "String", lookup: { via: ["loa_license"], field: state.name } });
  expect(saved.expression).toBeUndefined();
  const filtered = await post("/api/ask", { cs_id: cs, query: { dataset: loa, columns: [saved.name],
    filters: [{ field: saved.name, values: [expected] }] } });
  expect(filtered.row_count).toBeGreaterThan(0);
  expect(filtered.rows.every((r: any[]) => String(r[0]) === expected)).toBeTruthy();

  // Opened again, the field shows the same source, and can be pointed at another field.
  await page.reload();
  await row.click();
  await expect(panel).toContainText(`${state.label} of ${license.label}`);
  await panel.getByRole("button", { name: "Change…" }).click();
  const change = page.getByRole("dialog", { name: `Change where “${label}” is looked up` });
  await expect(change.getByLabel("Field to read")).toHaveValue(state.name);
  const other = license.fields.find((f: any) => f.expression.sql === "PRODUCER_USERID_C");
  await change.getByLabel("Field to read").selectOption(other.name);
  await change.getByRole("button", { name: "Change lookup" }).click();
  await expect(panel).toContainText(`${other.label} of ${license.label}`);
  await expect(page.getByText("Unsaved edits to")).toBeVisible();
  expect(errors).toEqual([]);
});
