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

test("delete objects and a domain through the change set, abandon it, find it again and reopen it", async ({ page, request }) => {
  const domain = "removal_demo";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Removal demo" } }));
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", { headers: developer, data: { kind, cs_id: cs, element_id: after.name, after } }));
  await edit("domain", { name: domain, label: "Removal demo" });
  await edit("dataset", {
    name: "removal_licenses", label: "Removal licenses", domain, row_meaning: "One license row", connection: "local",
    source: "PRODUCER_LICENSES", primary_key: ["license_id"],
    fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } },
             { name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } }],
  });
  await edit("dataset", {
    name: "removal_producers", label: "Removal producers", domain, row_meaning: "One producer", connection: "local",
    source: "PRODUCER_KEY", primary_key: ["producer_id"],
    fields: [{ name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } }],
  });
  await edit("relationship", {
    name: "removal_held_by", label: "License held by producer", domain, from: "removal_licenses", to: "removal_producers",
    from_columns: ["producer_id"], to_columns: ["producer_id"], cardinality: "many_to_one", join_type: "left_outer",
  });
  for (const [name, label] of [["removal_count", "License count"], ["removal_spare", "Spare count"]])
    await edit("metric", { name, label, domain, dataset: "removal_licenses",
      expression: { sql: "COUNT(removal_licenses.license_id)" }, datatype: "Integer" });
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const model = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements;

  // A metric is deleted from its panel; nothing else uses it.
  await page.goto("/#/metrics/removal_spare");
  await page.getByRole("button", { name: "Delete metric" }).click();
  let dialog = page.getByRole("dialog", { name: "Delete Spare count?" });
  await expect(dialog).toContainText(`This goes into ${cs}`);
  await expect(dialog.getByRole("list", { name: "Still used by" })).toHaveCount(0);
  await dialog.getByRole("button", { name: "Delete metric" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("link", { name: "Spare count" })).toBeHidden();
  expect((await model()).metric.removal_spare).toBeUndefined();

  // A dataset goes with its relationship, and the dialog names the metric that still measures it.
  await page.goto("/#/datasets/removal_licenses");
  await page.getByRole("button", { name: "Delete dataset" }).click();
  dialog = page.getByRole("dialog", { name: "Delete Removal licenses?" });
  await expect(dialog.getByRole("list", { name: "Deleted with it" })).toContainText("License held by producer");
  await expect(dialog.getByRole("list", { name: "Still used by" })).toContainText("License count");
  await shot(page, "delete-dataset");
  await dialog.getByRole("button", { name: "Cancel" }).click();

  // The domain goes with everything in it.
  await page.goto("/#/domain");
  await page.getByRole("button", { name: "Delete domain" }).click();
  dialog = page.getByRole("dialog", { name: "Delete Removal demo?" });
  const withIt = dialog.getByRole("list", { name: "Deleted with it" });
  await expect(withIt).toContainText("2 datasets");
  await expect(withIt).toContainText("1 relationship");
  await expect(withIt).toContainText("1 metric");
  await shot(page, "delete-domain");
  await dialog.getByRole("button", { name: "Delete domain" }).click();
  await expect(page.getByRole("heading", { level: 1, name: new RegExp(cs) })).toBeVisible();
  const elements = await model();
  expect(elements.domain[domain]).toBeUndefined();
  expect(elements.dataset.removal_licenses).toBeUndefined();
  expect(elements.relationship.removal_held_by).toBeUndefined();

  // Abandoning asks, logs the reason, and moves the change set out of the lists until asked for.
  await page.getByRole("button", { name: "Abandon…" }).click();
  dialog = page.getByRole("dialog", { name: `Abandon ${cs}?` });
  await dialog.getByLabel("Why (optional)").fill("Only a demo");
  await dialog.getByRole("button", { name: "Abandon" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Change sets" })).toBeVisible();
  const rows = page.getByRole("table").first();
  await expect(rows.getByRole("link", { name: cs })).toBeHidden();
  await expect(page.locator(".change-set-control select")).not.toContainText(cs);
  await page.getByRole("checkbox", { name: /Show abandoned/ }).check();
  await expect(rows.getByRole("row").filter({ has: page.getByRole("link", { name: cs }) })).toContainText("abandoned");
  await shot(page, "change-sets-abandoned");
  await rows.getByRole("link", { name: cs }).click();
  await expect(page.getByText("Abandoned by j.doe")).toContainText("Only a demo");
  await page.getByRole("button", { name: "Reopen" }).click();
  await expect(page.getByRole("button", { name: "Abandon…" })).toBeVisible();
  expect((await json(await request.get(`/api/changesets/${cs}`, { params: { full: false } }))).change_set.status).toBe("open");

  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto("/#/changesets");
  await shot(page, "change-sets-390");
  expect(errors).toEqual([]);
});
