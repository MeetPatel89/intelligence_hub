import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";

const inputs: { question: string; dialect: string; sql: string }[] = JSON.parse(
  readFileSync(new URL("../../../../samples/producer_licensing/studio_queries.json", import.meta.url), "utf8"),
);
const developer = { "X-User": "j.doe", "X-Role": "developer" };
const reviewer = { "X-User": "r.kim", "X-Role": "reviewer" };
const title = "Shell review fixtures";

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function prepareWorkspace(request: APIRequestContext) {
  const status = await json(await request.get("/api/status"));
  const session = await json(await request.post("/api/studio/sessions", {
    headers: developer,
    data: { title, request_key: randomUUID(), domain: "general", domain_label: "General",
      queries: inputs.map(input => ({ ...input, connection: status.connection })) },
  }));
  const path = `/api/studio/sessions/${session.id}`;
  const details = async () => json(await request.get(path, { headers: developer }));
  await json(await request.post(path + "/analyze", { headers: developer, data: { revision: session.revision } }));
  await expect.poll(async () => {
    const current = await details();
    return { analyzed: current.analyzed, running: current.state === "analyzing" };
  }).toEqual({ analyzed: inputs.length, running: false });

  let workspace = await details();
  for (const decision of workspace.decisions) {
    await json(await request.post(path + "/decisions/" + decision.id, {
      headers: reviewer, data: { revision: workspace.revision, choice: Object.keys(decision.options)[0] },
    }));
    workspace = await details();
  }
  await json(await request.post(path + "/validate", { headers: reviewer, data: { revision: workspace.revision } }));
  await expect.poll(async () => Boolean((await details()).report)).toBe(true);
  return details();
}

test.describe("catalog shell routes", () => {
  let workspace: Awaited<ReturnType<typeof prepareWorkspace>>;

  test.beforeAll(async ({ request }) => {
    workspace = await prepareWorkspace(request);
  });

  for (const width of [1440, 390]) {
    test(`keeps catalog and Studio routes readable at ${width}px`, async ({ page, request }, testInfo) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: width === 390 ? 844 : 960 });
      await page.addInitScript(({ cs, input }) => {
        localStorage.setItem("local.csId", cs);
        localStorage.setItem("local.workbench", JSON.stringify(input));
      }, { cs: workspace.cs_id, input: inputs[0] });
      const model = await json(await request.get("/api/model", { headers: developer, params: { cs: workspace.cs_id } }));
      const dataset = model.elements.dataset.producer_licenses;
      const datasetRoute = `datasets/${dataset.name}`;
      const session = `studio/${workspace.id}`;
      const queryId = workspace.report.queries[0].query;
      const queryRef = encodeURIComponent(`verified_query:${queryId}`);
      const metric = Object.keys(model.elements.metric || {})[0];
      const object = `studio/object/${encodeURIComponent(`dataset:${dataset.name}`)}?cs=${workspace.cs_id}`;
      const routes = [
        { name: "home", path: "home", heading: /^My work/, ready: "Model usage" },
        { name: "studio", path: "studio", heading: "Knowledge Studio", ready: "Modeling sessions" },
        { name: "domain", path: "domain", heading: model.elements.domain.general.label },
        { name: "model", path: "model", heading: "Model view" },
        { name: "datasets", path: "datasets", heading: "Datasets" },
        { name: "dataset", path: datasetRoute, heading: dataset.label },
        ...["Fields", "Relationships", "Values", "Checks", "Code"].map(tab => ({
          name: `dataset-${tab.toLowerCase()}`, path: `${datasetRoute}?tab=${tab}`, heading: dataset.label,
        })),
        { name: "relationships", path: "relationships", heading: "Relationships" },
        { name: "metrics", path: "metrics", heading: "Metrics" },
        ...(metric ? [{ name: "metric", path: `metrics/${metric}`, heading: "Metrics" }] : []),
        { name: "values", path: "values", heading: "Value mappings" },
        { name: "queries", path: "queries", heading: "Verified queries" },
        { name: "runs", path: "runs", heading: "Agent runs" },
        { name: "verify", path: "verify", heading: "Verify / ask" },
        { name: "changesets", path: "changesets", heading: "Change sets" },
        { name: "change-set-review", path: `changesets/${workspace.cs_id}`, heading: workspace.cs_id },
        { name: "issues", path: "issues", heading: "Issues and corrections" },
        { name: "technical", path: "technical", heading: "Technical catalog" },
        { name: "import", path: "studio/import?resume=1", heading: "Add queries" },
        { name: "compare", path: "studio/compare", heading: "Compare variants" },
        { name: "evidence", path: "studio/evidence", heading: "SQL evidence" },
        { name: "create", path: "studio/create", heading: "Create object" },
        { name: "create-definition", path: `studio/create/concept?name=Test+concept&cs=${workspace.cs_id}`, heading: "Test concept" },
        { name: "source", path: "studio/source", heading: "Technical catalog" },
        { name: "library", path: "studio/library", heading: "Query library and catalog" },
        { name: "library-query", path: `studio/library/${queryRef}`, heading: "Query library and catalog" },
        { name: "object-editor", path: object, heading: dataset.label },
        { name: "inbox", path: "studio/inbox", heading: "Decision inbox" },
        { name: "session-queries", path: session, heading: title, ready: "Queries" },
        { name: "session-query-details", path: `${session}/queries/${workspace.queries[0].artifact}`, heading: title, ready: inputs[0].question },
        { name: "session-import", path: `${session}/import`, heading: "Add queries" },
        { name: "session-findings", path: `${session}/findings`, heading: title, ready: "Findings" },
        { name: "session-review", path: `${session}/review`, heading: title, ready: "Review decisions" },
        { name: "session-validation", path: `${session}/validate/${queryId}`, heading: title, ready: "Reference comparison" },
        { name: "session-publish", path: `${session}/publish`, heading: title, ready: "Publish knowledge model" },
      ];
      const errors: string[] = [];
      page.on("pageerror", error => errors.push(error.message));
      const main = page.getByRole("main");

      for (const { name, path, heading, ready } of routes) {
        await test.step(name, async () => {
          await page.goto(`/#/${path}`);
          await expect(main.getByRole("heading", { level: 1, name: heading, exact: true })).toBeVisible();
          if (ready) await expect(main.getByRole("heading", { name: ready, exact: true })).toBeVisible();
          await expect(main.getByText("Loading…", { exact: true })).toHaveCount(0);
          await main.evaluate(element => element.scrollTo(0, 0));
          const overflow = await page.evaluate(() =>
            [document.documentElement, document.querySelector("main")!, document.querySelector(".page")!]
              .filter(el => el.scrollWidth > el.clientWidth + 1)
              .map(el => ({ element: el.className || el.tagName, scroll: el.scrollWidth, width: el.clientWidth })),
          );
          expect(overflow).toEqual([]);
          const axe = await new AxeBuilder({ page }).withRules(["color-contrast"]).analyze();
          expect(axe.violations).toEqual([]);
          expect(errors).toEqual([]);
          await page.screenshot({ path: testInfo.outputPath(`${name}.png`), animations: "disabled" });
        });
      }
    });
  }
});

test("opens the selected domain's datasets without loading source tables", async ({ page, request }) => {
  const { id: cs } = await json(await request.post("/api/changesets", {
    headers: developer, data: { title: "Dataset navigation" },
  }));
  const empty = "navigation_empty";
  const populated = "navigation_populated";
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", {
      headers: developer, data: { kind, cs_id: cs, element_id: after.name, after },
    }));
  await edit("domain", { name: empty, label: "Empty domain" });
  await edit("domain", { name: populated, label: "Populated domain" });
  await edit("dataset", {
    name: "navigation_licenses", label: "License rows", domain: populated, row_meaning: "One source license row",
    connection: "local", source: "PRODUCER_LICENSES",
    fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } }],
  });

  await page.addInitScript(({ cs, empty }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", empty);
  }, { cs, empty });
  const sourceRequests: string[] = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/technical/tables") sourceRequests.push(request.url());
  });
  await page.goto("/#/home");
  const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
  const datasets = navigation.getByRole("link", { name: "Datasets", exact: true });
  const main = page.getByRole("main");
  await datasets.click();
  await expect(page).toHaveURL(/#\/datasets$/);
  await expect(datasets).toHaveAttribute("aria-current", "page");
  await expect(main.getByRole("heading", { name: "Datasets", exact: true })).toBeVisible();
  await expect(main.getByText("No datasets in this domain.")).toBeVisible();
  await expect(main.getByRole("link", { name: "Technical catalog" })).toHaveAttribute("href", "#/technical");
  expect(sourceRequests).toEqual([]);

  await page.getByRole("combobox", { name: "Domain", exact: true }).selectOption(populated);
  await expect(page).toHaveURL(/#\/home$/);
  await datasets.click();
  await expect(page).toHaveURL(/#\/datasets$/);
  await expect(main.getByText("One source license row")).toBeVisible();
  await main.getByRole("link", { name: "License rows", exact: true }).click();
  await expect(page).toHaveURL(/#\/datasets\/navigation_licenses$/);
  await expect(main.getByRole("heading", { name: "License rows", exact: true })).toBeVisible();
  expect(sourceRequests).toEqual([]);
});

test("opens mobile navigation and creates a draft with the keyboard", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#/home");
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
  await expect(navigation).toBeHidden();
  await menu.click();
  await expect(navigation).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await menu.click();
  await navigation.getByRole("link", { name: "Change sets", exact: true }).click();
  await expect(navigation).toBeHidden();
  await expect(page.getByRole("heading", { name: "Change sets", exact: true })).toBeVisible();

  const open = page.getByRole("button", { name: "New change set" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "New change set" });
  const titleField = dialog.getByLabel("Change set title");
  await expect(titleField).toBeFocused();
  await titleField.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();
  await open.click();
  await titleField.fill("Draft from the header");
  await titleField.press("Enter");
  await expect(dialog).toBeHidden();
  const review = page.getByRole("banner").getByRole("link", { name: "Review" });
  await review.click();
  await expect(page.getByRole("main").getByLabel("Change set title")).toHaveValue("Draft from the header");
});
