import { expect, test, type APIResponse } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

const SQL = `SELECT a.AGENT_AGENCY_LIC_ID_C AS license_id, a.LIC_JURIS_ID_C AS state, a.LIC_STATUS_C AS status,
       CASE WHEN b.PRODUCER_IND_ID = '1001' THEN 'Individual' ELSE 'Agency' END AS producer_type,
       c.PROMPT_BUS_CODE
FROM dbo.PRODUCER_LICENSES a
LEFT JOIN dbo.PRODUCER_KEY b ON a.PRODUCER_USERID_C = b.PRODUCER_USERID_C
LEFT JOIN dbo.PRODUCER_LOA c ON a.AGENT_AGENCY_LIC_ID_C = c.AGENT_AGENCY_LIC_ID_C`;

test("turn reviewed SQL into a base query that agents can filter", async ({ page, request }) => {
  const domain = "base_query_authoring";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Base queries" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Base query authoring" } } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));

  // From a row on Add queries: the SQL travels to Create object with the type already chosen.
  await page.goto("/#/studio/import");
  await page.getByLabel("Business question 1").fill("Which lines of authority does each license carry?");
  await page.getByLabel("SQL 1").fill(SQL);
  await page.getByRole("combobox", { name: "Dialect", exact: true }).selectOption("tsql");
  await page.getByRole("button", { name: "Save as base query" }).click();
  await expect(page.getByRole("heading", { name: "Create object" })).toBeVisible();
  await expect(page.getByLabel("Object type")).toHaveValue("base_query");
  await expect(page.getByText(/start with the SQL from “Which lines of authority/)).toBeVisible();
  await page.getByLabel("Name", { exact: true }).fill("License lines of authority");
  await page.getByRole("button", { name: "Open editor" }).click();

  // The editor reads the output columns straight away and proposes one field per column.
  const fields = page.getByRole("region", { name: "Proposed fields" });
  await expect(fields.getByRole("textbox", { name: "Field name for producer_type" })).toHaveValue("producer_type");
  await expect(fields.getByRole("textbox", { name: "Label for PROMPT_BUS_CODE" })).toHaveValue("Prompt bus code");
  await expect(page.getByRole("textbox", { name: "Base query SQL" })).toContainText("LEFT JOIN dbo.PRODUCER_LOA");
  await page.getByLabel("One row is…").fill("One line of authority on a producer license");
  await fields.getByRole("checkbox", { name: "Use status" }).uncheck();
  await expect(fields.getByRole("textbox", { name: "Field name for status" })).toBeDisabled();

  // Editing the SQL makes the columns stale until they are read again.
  const save = page.getByRole("button", { name: "Create in change set" });
  await page.getByRole("textbox", { name: "Base query SQL" }).fill(SQL + "\nORDER BY 1");
  await expect(page.getByText("The SQL changed. Read the columns again before saving.")).toBeVisible();
  await expect(save).toBeDisabled();
  await page.getByRole("button", { name: "Read columns again" }).click();
  await expect(page.getByText(/Remove ORDER BY/)).toBeVisible();
  await expect(save).toBeDisabled();
  await page.getByRole("textbox", { name: "Base query SQL" }).fill(SQL);
  await page.getByRole("button", { name: "Read columns again" }).click();
  await expect(fields.getByRole("checkbox", { name: "Use status" })).not.toBeChecked();
  await save.click();

  await expect(page.getByRole("heading", { name: "License lines of authority" }).first()).toBeVisible();
  const model = await json(await request.get("/api/model", { params: { cs } }));
  const saved = model.elements.base_query.license_lines_of_authority;
  expect(saved.fields.map((f: any) => f.name)).toEqual(["license_id", "state", "producer_type", "prompt_bus_code"]);
  expect(saved.row_meaning).toBe("One line of authority on a producer license");
  expect(saved.dialect).toBe("tsql");

  // Agents query it with their own filters.
  const answer = await json(await request.post("/api/ask", { headers: developer, data: { cs_id: cs, query: {
    type: "rows", dataset: "license_lines_of_authority", columns: ["license_id", "state"],
    filters: [{ field: "state", op: "eq", values: ["GA"] }] } } }));
  expect(answer.error).toBeUndefined();
  expect(answer.rows.length).toBeGreaterThan(0);
  expect(answer.rows.every((row: unknown[]) => row[1] === "GA")).toBeTruthy();

  await page.goto("/#/datasets");
  const row = page.getByRole("main").locator(".list-row").filter({ hasText: "License lines of authority" });
  await expect(row).toContainText("base query");

  // From a verified query: its parameters take their reviewed values in the base query's SQL.
  await json(await request.post("/api/edit", { headers: developer, data: { kind: "verified_query", cs_id: cs,
    element_id: "licenses_in_state", after: { name: "licenses_in_state", domain, question: "Which licenses are in a state?",
      sql: "SELECT AGENT_AGENCY_LIC_ID_C AS license_id, LIC_STATUS_C AS status FROM dbo.PRODUCER_LICENSES WHERE LIC_JURIS_ID_C = :state",
      dialect: "tsql", status: "draft", parameters: [{ name: "state", datatype: "String", default: "GA" }] } } }));
  await page.goto(`/#/studio/object/${encodeURIComponent("verified_query:licenses_in_state")}?cs=${cs}`);
  await page.getByRole("button", { name: "Save as base query" }).click();
  await expect(page.getByLabel("Object type")).toHaveValue("base_query");
  await page.getByLabel("Name", { exact: true }).fill("Licenses in Georgia");
  await page.getByRole("button", { name: "Open editor" }).click();
  await expect(page.getByText(/Parameters now use their reviewed values: state = 'GA'/)).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Base query SQL" })).toContainText("LIC_JURIS_ID_C = 'GA'");
  await expect(page.getByRole("button", { name: "Create in change set" })).toBeEnabled();
  expect(errors).toEqual([]);
});
