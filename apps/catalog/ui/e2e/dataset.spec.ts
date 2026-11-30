import { expect, test, type APIResponse, type Page } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS; // set to a directory to keep screenshots of each state

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function shot(page: Page, name: string) {
  if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
}

test("author a dataset: one draft across tabs, live key check, value mapping from data, distinct rows", async ({ page, request }) => {
  const domain = "dataset_authoring";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Dataset authoring" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Dataset authoring" } } }));
  const { dataset_id: id } = await json(await request.post("/api/technical/publish", { headers: developer,
    data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  const model = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements;
  const fields = (await model()).dataset[id].fields;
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
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Fields/ }).click();
  await expect(page.getByText("Unsaved edits to")).toBeVisible();
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Overview/ }).click();
  await expect(page.getByLabel("One row is…")).toHaveValue("One license status period of a producer in a state");

  // The key is checked against the draft as it is picked.
  const keyFields = page.getByRole("group", { name: "Key fields" });
  await keyFields.getByRole("combobox").selectOption(name("PRODUCER_USERID_C"));
  await expect(page.getByText(/appears? on more than one of 6 rows/)).toBeVisible();
  await keyFields.getByRole("combobox").selectOption(name("AUDIT"));
  await expect(page.getByText(/1 key value appears on more than one of 6 rows/)).toBeVisible();
  await keyFields.getByRole("combobox").selectOption(name("AGENT_AGENCY_LIC_ID_C"));
  await expect(page.getByText("Unique across 6 rows")).toBeVisible();
  await keyFields.getByRole("button", { name: `Remove ${label("AGENT_AGENCY_LIC_ID_C")}` }).click();
  await keyFields.getByRole("button", { name: `Remove ${label("AUDIT")}` }).click();
  await keyFields.getByRole("button", { name: `Remove ${label("PRODUCER_USERID_C")}` }).click();
  await expect(page.getByText("No key: answers cannot promise one row per record.")).toBeVisible();
  await shot(page, "overview");
  await page.getByRole("button", { name: "Save to change set" }).click();
  await expect(page.getByText("Unsaved edits to")).toBeHidden();
  expect((await model()).dataset[id].row_meaning).toBe("One license status period of a producer in a state");

  // A value mapping is created from the codes the field holds, then labelled and attached.
  await page.getByRole("navigation", { name: "Dataset tabs" }).getByRole("link", { name: /^Fields/ }).click();
  const status = label("LIC_STATUS_C");
  await page.getByRole("list", { name: "Fields" }).getByRole("button", { name: new RegExp(`^${status}`) }).click();
  const panel = page.getByRole("region", { name: `Field ${status}` });
  await expect(panel.getByRole("list", { name: `Most common values of ${status}` })).toContainText("7010");
  await panel.getByRole("button", { name: "Create from this field's values" }).click();
  await panel.getByLabel("Business label for 7011").fill("Terminated");
  await panel.getByRole("group", { name: "Synonyms for 7011" }).getByRole("textbox").fill("ended,");
  await shot(page, "fields");
  await panel.getByRole("button", { name: "Save mapping" }).click();
  await expect(panel.getByRole("button", { name: "Save mapping" })).toBeHidden();
  await page.getByRole("button", { name: "Save to change set" }).click();
  await expect(page.getByText("Unsaved edits to")).toBeHidden();
  let elements = await model();
  const mapping = elements.dataset[id].fields.find((f: any) => f.name === name("LIC_STATUS_C")).value_mapping;
  expect(elements.value_mapping[mapping].values.map((v: any) => v.value).sort()).toEqual(["7010", "7011", "7013"]);
  expect(elements.value_mapping[mapping].values.find((v: any) => v.value === "7011")).toMatchObject({ label: "Terminated", synonyms: ["ended"] });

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

  // A second dataset whose rows are distinct combinations of six fields: the business grain, without SQL.
  await page.getByRole("button", { name: "New dataset of distinct rows" }).click();
  const dialog = page.getByRole("dialog", { name: "New dataset of distinct rows" });
  await dialog.getByLabel("Name", { exact: true }).fill("License status periods");
  await dialog.getByLabel("One row is…").fill("One status period of a producer's license in a state");
  const grain = ["PRODUCER_USERID_C", "LIC_JURIS_ID_C", "LIC_STATUS_C", "LIC_TERM_DATE_D", "RENEWAL_DATE_D", "TRAN_EFT_DATE_D"];
  for (const column of grain) await dialog.getByRole("combobox", { name: "Add to grain fields" }).selectOption(name(column));
  await expect(dialog.getByRole("status")).toHaveText("6 source rows → 3 rows");
  await shot(page, "distinct");
  await dialog.getByRole("button", { name: "Create dataset" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "License status periods" })).toBeVisible();
  await expect(page.getByText("Distinct rows", { exact: true })).toBeVisible();
  await expect(page.getByText("Unique across 3 rows")).toBeVisible();
  elements = await model();
  expect(elements.dataset.license_status_periods).toMatchObject({ distinct: true, primary_key: grain.map(name), source: "PRODUCER_LICENSES" });
  const answer = await json(await request.post("/api/ask", { headers: developer, data: { cs_id: cs,
    query: { type: "rows", dataset: "license_status_periods", count: {} } } }));
  expect(answer.rows).toEqual([[3]]);

  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto(`/#/datasets/${id}?tab=Fields`);
  await expect(page.getByRole("list", { name: "Fields" })).toBeVisible();
  await shot(page, "fields-390");
  expect(errors).toEqual([]);
});
