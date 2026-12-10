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
