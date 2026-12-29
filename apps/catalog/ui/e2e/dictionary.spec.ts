import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page, type Route } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS; // set to a directory to keep screenshots of each state

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function shot(page: Page, name: string) {
  if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true, style: ".toasts { display: none }" });
}

async function accessible(page: Page, ...within: string[]) {
  let axe = new AxeBuilder({ page });
  for (const selector of within.length ? within : ["main"]) axe = axe.include(selector);
  expect((await axe.analyze()).violations).toEqual([]);
}

/** A data dictionary as a CSV file: one domain with one table of the fixture source. */
function dictionary(domain: string, rows: string[]) {
  const content = ["Type,Domain,Table,Column,Label,Description", `domain,${domain},,,${domain},Codes used when a license is checked.`,
    ...rows.map(row => `${row.split(",")[0]},${domain},${row.split(",").slice(1).join(",")}`)].join("\r\n");
  return { name: "loa-codes.csv", mimeType: "text/csv", buffer: Buffer.from(content) };
}

// A table no other file publishes, described in part: one column has no description and one is not in the source.
const CODES = dictionary("Reference codes", [
  "table,RegEd_LOA_Codes_Licenses,,LOA codes,One row per line-of-authority code and state.",
  "column,RegEd_LOA_Codes_Licenses,State,State,State the code applies in.",
  "column,RegEd_LOA_Codes_Licenses,ProductLine,Product line,",
  "column,RegEd_LOA_Codes_Licenses,Not_There,Missing,A column the source does not have.",
]);
// Checked and never imported.
const AUTHORITIES = dictionary("Dictionary check", [
  "table,PRODUCER_LOA,,Lines of authority,",
  "column,PRODUCER_LOA,PROMPT_BUS_CODE,Business code,",
]);

// What having a model write the missing text would take, as the server says it when a chat model is configured.
const estimate = { available: true, model: "fake:chat", datasets: 1, definitions: 2, attributes: 3, calls: 1, input_tokens: 900,
  output_tokens: 300, cost_micro_usd: 1200, budget: { max_model_calls: 1000, max_cost_micro_usd: null }, goes: 1 };
/** An import's record with a model's work on it in this state, or with none. */
const record = (state: string | null, fill: object = {}, more: object = {}) => ({
  id: "IMP-demo", kind: "dictionary", title: "licensing.xlsx", created_by: "j.doe", created_at: "2026-12-01T10:00:00+00:00",
  options: {}, change_set_id: "CS-DEMO", version: 3, beat_at: null, fill_state: state,
  summary: { create: { dataset: 3, field: 12 }, update: {}, unchanged: 0, unreviewed: 15, held: 0, held_change_set: null, removed: 0,
    domains: [], datasets: 3, issues: { errors: 0, warnings: 0 }, matched: { tables: 3, of: 3, columns: 12, columns_of: 12 } },
  fill: state ? { total: 3, done: 1, written: 4, waiting: 0, unknown: 1, discarded: 0, superseded: 0, failed: 0, calls: 1, tokens: 1500,
    cost_micro_usd: 900, model: "fake:chat", versions: [], left: null, reason: null, held_change_set: null, ...fill } : null,
  ...more,
});
/** Answer a request with what the server says, changed: the fixture has no chat model, and a page is told there is one. */
async function changed(route: Route, change: (body: any) => unknown) {
  const response = await route.fetch({ headers: { ...route.request().headers(), accept: "application/json" } });
  await route.fulfill({ response, json: change(await response.json()) });
}

const step = (page: Page) => page.getByRole("list", { name: "Steps of an import" }).locator('[aria-current="step"]');
const persona = (page: Page) => page.getByRole("combobox", { name: "Persona", exact: true });

test("a data dictionary becomes a catalog, and what nobody reviewed says so until someone does", async ({ page, request }) => {
  await page.addInitScript(() => localStorage.setItem("local.domain", "reference_codes"));
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const main = page.getByRole("main");
  const toast = (text: string) => page.getByRole("status").filter({ hasText: text });

  // Choose a file: what one is, and a filled template to start from.
  await page.goto("/#/dictionary");
  await expect(step(page)).toContainText("Choose a file");
  const download = page.waitForEvent("download");
  await page.getByRole("group", { name: "Download a filled template" }).getByRole("button", { name: "CSV" }).click();
  expect((await download).suggestedFilename()).toBe("data-dictionary-template.csv");
  await shot(page, "dictionary-file");
  await accessible(page);

  // Check: what was read, what the source has of it and what importing would do. Nothing is written.
  await page.getByLabel("Data dictionary file").setInputFiles(CODES);
  const outcome = page.getByRole("region", { name: "What this import does" });
  await expect(outcome).toContainText("Creates 1 domain, 1 dataset and 2 fields.");
  await expect(step(page)).toContainText("Check and choose");
  await expect(page.getByRole("list", { name: "What the source has of the file" }))
    .toContainText("2 of 3 columns found; 1 is not in its table and is left out");
  await page.getByRole("button", { name: "Columns not in the source (1)" }).click();
  await expect(page.getByRole("table", { name: "Columns not in the source" })).toContainText("Not_There");

  // How much comes in: each choice says what it brings and what that means.
  const scope = page.getByRole("group", { name: "How much comes in" });
  const described = scope.getByRole("radio", { name: "Only what the dictionary describes" });
  const everything = scope.getByRole("radio", { name: "Everything this connection can see" });
  await expect(described).toBeChecked();
  await expect(described).toHaveAccessibleDescription(/1 new dataset and 2 new fields.*1 field has no description/s);
  await expect(everything).toHaveAccessibleDescription(/\d+ new datasets and \d+ new fields.*likelier to be wrong.*whatever their own access to the database/s);
  await scope.getByText("Everything this connection can see", { exact: true }).click();
  await expect(everything).toBeChecked();
  await expect(outcome).toContainText(/Creates 2 domains, \d+ datasets and \d+ fields\./);
  await expect(page.getByLabel("Domain for the tables your file does not describe")).toHaveValue("Other tables");
  await scope.getByText("Only what the dictionary describes", { exact: true }).click();
  await expect(outcome).toContainText("Creates 1 domain, 1 dataset and 2 fields.");

  // It is published at once unless chosen otherwise. No model is configured, and the choice to fill gaps says so.
  await expect(page.getByRole("group", { name: "When it is imported" }).getByRole("radio", { name: "Publish now" })).toBeChecked();
  const fill = page.getByRole("group", { name: "Fill gaps with AI" }).getByRole("checkbox", { name: "Have a model write what your file leaves out" });
  await expect(fill).toBeDisabled();
  await expect(fill).toHaveAccessibleDescription(/No chat model is configured/);
  await expect(outcome).toContainText("Publishes a new catalog version at once, with 4 definitions marked unreviewed.");
  await shot(page, "dictionary-check");
  await accessible(page);
  expect((await json(await request.get("/api/model", { headers: developer }))).elements.domain.reference_codes).toBeUndefined();

  // Import: one step, and the page says what was made and that nobody has reviewed it.
  await outcome.getByRole("button", { name: "Import and publish" }).click();
  await expect(page).toHaveURL(/#\/dictionary\/.+/);
  const made = page.getByRole("region", { name: "What the import made" });
  await expect(made).toContainText("Created 1 domain, 1 dataset and 2 fields.");
  await expect(made).toContainText("4 definitions are published and marked Unreviewed.");
  await expect(step(page)).toContainText("Done");
  await shot(page, "dictionary-done");
  await accessible(page);

  // An answer that uses them says so above its result, naming each and where it came from.
  await made.getByRole("button", { name: "Ask a question" }).click();
  await expect(page).toHaveURL(/#\/ask/);
  const ask = async () => {
    const question = page.getByRole("textbox", { name: "Business question" });
    await question.fill("Show LOA codes");
    await question.press("Enter");
  };
  await ask();
  const notice = page.getByRole("region", { name: /^What this answer rests on/ });
  await expect(notice).toContainText("This answer uses 3 definitions nobody has reviewed.");
  await expect(notice.getByRole("list", { name: "Unreviewed definitions this answer used" }).getByRole("listitem")).toHaveText([
    "LOA codes · from your dictionary", "LOA codes › State · from your dictionary", "LOA codes › Product line · from your dictionary"]);
  await shot(page, "dictionary-answer");
  await accessible(page, ".trust-notices");

  // A definition opens in the Inspector, which says where it came from, and is marked reviewed there.
  await notice.getByRole("button", { name: "LOA codes › State" }).click();
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  await expect(panel).toContainText("Unreviewed · from your dictionary");
  await expect(panel).toContainText("It was published from a data dictionary, and no person has checked it since.");
  await expect(panel.getByRole("link", { name: "loa-codes.csv" })).toBeVisible();
  await shot(page, "dictionary-inspector");
  await accessible(page, ".inspector .cert-badges", ".unreviewed-note");
  await panel.getByRole("button", { name: "Mark reviewed" }).click();
  await expect(toast("1 definition marked reviewed")).toBeVisible();
  await expect(panel).not.toContainText("Unreviewed");
  await panel.getByRole("button", { name: "Close side panel" }).click();

  // The Model view shows the state on the dataset's card.
  await page.goto("/#/model");
  await expect(page.locator(".ds-node.unreviewed")).toContainText("LOA codes");

  // Home counts what is left and leads to it: the datasets with something unreviewed.
  await page.goto("/#/home");
  const tile = main.getByRole("link", { name: /Definitions to review/ });
  await expect(tile).toContainText("3");
  await expect(tile).toContainText("1 of 4 reviewed");
  await tile.click();
  await expect(page).toHaveURL(/#\/datasets\?show=unreviewed/);
  const banner = main.getByRole("region", { name: "Unreviewed definitions" });
  await expect(banner).toContainText("2 of the 3 definitions in the datasets of Reference codes have not been reviewed.");
  await expect(banner.getByRole("progressbar", { name: "Definitions reviewed" })).toHaveAttribute("aria-valuenow", "1");
  await expect(main.getByRole("button", { name: "Unreviewed 1" })).toHaveAttribute("aria-pressed", "true");
  await shot(page, "dictionary-datasets");
  await accessible(page);

  // The dataset's page says how far the review is, narrows the fields to those left, and marks the rest at once.
  await main.getByRole("link", { name: "LOA codes" }).click();
  await expect(banner).toContainText("2 of the 3 definitions in LOA codes have not been reviewed.");
  await banner.getByRole("link", { name: "Review field by field" }).click();
  await expect(main.getByRole("button", { name: "Unreviewed 1" })).toHaveAttribute("aria-pressed", "true");
  await expect(main.getByRole("list", { name: "Fields" }).getByRole("listitem")).toHaveText([/^Product line/]);
  await shot(page, "dictionary-fields");
  await accessible(page, ".review-banner", ".field-list-pane");
  await banner.getByRole("button", { name: "Mark all reviewed…" }).click();
  const dialog = page.getByRole("dialog", { name: "Mark LOA codes as reviewed" });
  await expect(dialog).toContainText("accepts the 2 unreviewed definitions as published");
  await dialog.getByRole("button", { name: "Mark reviewed" }).click();
  await expect(toast("2 definitions marked reviewed")).toBeVisible();
  await expect(banner).toHaveCount(0);

  // What is left is the domain's own definition: its page says so and marks it.
  await page.goto("/#/domain");
  await expect(banner).toContainText("1 of the 4 definitions in Reference codes has not been reviewed.");
  await main.getByRole("button", { name: "Mark reviewed" }).click();
  await expect(banner).toHaveCount(0);
  const review = await json(await request.get("/api/review", { headers: developer }));
  expect(review.domains.find((one: { name: string }) => one.name === "reference_codes")).toMatchObject({ total: 4, unreviewed: 0 });

  // Reviewed is not certified: the answer now says that, quietly, and no longer warns.
  await page.goto("/#/ask");
  await ask();
  await expect(notice).toContainText("This answer uses 3 definitions that are not certified");
  await expect(notice).not.toContainText("nobody has reviewed");
  await accessible(page, ".trust-notices");
  expect(errors).toEqual([]);
});

test("who may not publish at once imports for review, and a viewer is told who imports", async ({ page }) => {
  await page.goto("/#/dictionary");
  await persona(page).selectOption("a.patel");
  await page.getByLabel("Data dictionary file").setInputFiles(AUTHORITIES);
  const publish = page.getByRole("group", { name: "When it is imported" });
  await expect(publish.getByRole("radio", { name: "Review first" })).toBeChecked();
  await expect(publish.getByRole("radio", { name: "Publish now" })).toBeDisabled();
  await expect(publish.getByRole("radio", { name: "Publish now" })).toHaveAccessibleDescription(/is for developers and reviewers/);
  const outcome = page.getByRole("region", { name: "What this import does" });
  await expect(outcome).toContainText("Leaves one change set of proposals for a reviewer. Nothing is published.");
  await expect(outcome.getByRole("button", { name: "Import for review" })).toBeEnabled();
  await shot(page, "dictionary-owner");
  await accessible(page);

  await persona(page).selectOption("m.chen");
  await expect(page.getByText("Importing is for people who maintain the catalog")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Data dictionary" })).toHaveCount(0);
});

test("with a model, the check says what filling the gaps takes, and its work is followed, stopped and continued", async ({ page }) => {
  // The fixture has no chat model. The page is told there is one and what a fill-in would take; the rest of
  // what the server answers is kept.
  await page.route("**/api/dictionary", route => changed(route, body => ({ ...body, fill: { ...body.fill, available: true, model: "fake:chat" } })));
  const later = { available: false, reason: "A model fills gaps in what is published. With “Review first”, use “Describe with AI” on a dataset or a domain once it is." };
  await page.route("**/api/dictionary/check", route => changed(route, body => ({ ...body, fill: body.options.publish ? estimate : later })));

  await page.goto("/#/dictionary");
  await page.getByLabel("Data dictionary file").setInputFiles(AUTHORITIES);
  const fill = page.getByRole("group", { name: "Fill gaps with AI" }).getByRole("checkbox", { name: "Have a model write what your file leaves out" });
  await expect(fill).toBeChecked();
  await expect(fill).toHaveAccessibleDescription(
    /3 texts for 2 definitions in 1 dataset.*About 1 model call and 1,200 tokens to fake:chat, about \$0\.0012.*never sent rows of data.*can be wrong.*never changes text that came from a file or from a person/s);
  const outcome = page.getByRole("region", { name: "What this import does" });
  await expect(outcome).toContainText("Then a model writes 3 missing texts in the background.");
  await shot(page, "dictionary-fill-choice");
  await accessible(page);
  // Left for review there is nothing published for a model to fill, and the choice says so.
  await page.getByRole("group", { name: "When it is imported" }).getByText("Review first", { exact: true }).click();
  await expect(fill).toBeDisabled();
  await expect(fill).toHaveAccessibleDescription(/Review first/);
  await expect(outcome).not.toContainText("a model writes");

  // A model at work on an import: how far it is, what it wrote, and Stop and Continue.
  let kept = record("running");
  await page.route("**/api/dictionary/imports/IMP-demo", route => route.fulfill({ json: kept }));
  await page.route("**/api/dictionary/imports/IMP-demo/stop", route => {
    kept = record("stopped", { left: 2, reason: "Stopped by j.doe." });
    return route.fulfill({ json: kept });
  });
  await page.route("**/api/dictionary/imports/IMP-demo/continue", route => {
    kept = record("done", { done: 3, written: 9, left: 0 });
    return route.fulfill({ status: 202, json: kept });
  });
  await page.goto("/#/dictionary/IMP-demo");
  const work = page.getByRole("region", { name: "AI fill-in" });
  await expect(work).toContainText("At work");
  await expect(work.getByRole("progressbar", { name: "Datasets a model has described" })).toHaveAttribute("aria-valuenow", "1");
  await expect(work).toContainText("1 of 3 datasets described");
  await expect(work).toContainText("4 texts written · 1 text the model left empty");
  await shot(page, "dictionary-fill-running");
  await accessible(page);
  await work.getByRole("button", { name: "Stop" }).click();
  await expect(work).toContainText("Stopped by j.doe.");
  await expect(work).toContainText("2 datasets are left. Continue goes on with them");
  await expect(work).toContainText("is not asked for it again here");
  await work.getByRole("button", { name: "Continue" }).click();
  await expect(work).toContainText("Finished");
  await expect(work).toContainText("9 texts written");
  await expect(work.getByRole("button", { name: "Continue" })).toHaveCount(0);

  // Home shows a model at work, so the page can be left.
  kept = record("running");
  await page.route(/\/api\/dictionary\/imports\?working=true/, route => route.fulfill({ json: { imports: [kept] } }));
  await page.goto("/#/home");
  const line = page.locator(".fill-line");
  await expect(line.getByRole("link", { name: "AI fill-in: licensing.xlsx" })).toBeVisible();
  await expect(line.getByRole("button", { name: "Stop" })).toBeVisible();
  await accessible(page, ".fill-line");
});

test("a model's work is offered after an import and on a dataset's page, with what it takes before it starts", async ({ page }) => {
  // The dataset is the one the first test imported.
  await page.addInitScript(() => localStorage.setItem("local.domain", "reference_codes"));
  await page.route("**/api/status", route => changed(route, body => ({ ...body, llm: { ...body.llm, configured: true } })));

  // An import published without it: the page offers it, says what it takes, and follows it once started.
  let kept = record(null);
  let started = 0;
  await page.route("**/api/dictionary/imports/IMP-demo", route => route.fulfill({ json: kept }));
  await page.route("**/api/dictionary/imports/IMP-demo/fill", route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { ...estimate, publish: true } });
    started += 1;
    kept = record("running");
    return route.fulfill({ status: 202, json: kept });
  });
  await page.goto("/#/dictionary/IMP-demo");
  const offer = page.getByRole("region", { name: "Fill gaps with AI" });
  await expect(offer).toContainText("never rows of data");
  await offer.getByRole("button", { name: "See what it takes…" }).click();
  const dialog = page.getByRole("dialog", { name: "Fill gaps with AI" });
  await expect(dialog).toContainText("3 texts for 2 definitions in 1 dataset");
  await expect(dialog).toContainText("About 1 model call and 1,200 tokens to fake:chat, about $0.0012.");
  await expect(dialog).toContainText("What it writes is published as it arrives, in batches.");
  expect(started).toBe(0);
  await accessible(page, "dialog");
  await shot(page, "dictionary-fill-offer");
  await dialog.getByRole("button", { name: "Start" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("region", { name: "AI fill-in" })).toContainText("At work");
  await expect(offer).toHaveCount(0);
  expect(started).toBe(1);

  // On a dataset that lacks text: the same, for that dataset. Someone who may not publish is told it waits.
  let scope: unknown = null;
  await page.route("**/api/dictionary/describe/estimate", route => {
    scope = route.request().postDataJSON();
    return route.fulfill({ json: { ...estimate, publish: false } });
  });
  const described = record("running", {}, { id: "IMP-desc", kind: "describe", title: "LOA codes", version: null, change_set_id: null, summary: {} });
  await page.route("**/api/dictionary/describe", route => route.fulfill({ status: 202, json: described }));
  await page.route("**/api/dictionary/imports/IMP-desc", route => route.fulfill({ json: described }));
  await page.goto("/#/datasets/reged_loa_codes_licenses");
  await page.getByRole("main").getByRole("button", { name: "Describe with AI" }).click();
  const describe = page.getByRole("dialog", { name: "Describe LOA codes with AI" });
  await expect(describe).toContainText("3 texts for 2 definitions in 1 dataset");
  await expect(describe).toContainText("What it writes waits as proposals in a change set, for a developer or a reviewer to accept.");
  expect(scope).toEqual({ datasets: ["reged_loa_codes_licenses"] });
  await describe.getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/#\/dictionary\/IMP-desc$/);
  await expect(page.getByRole("main")).toContainText("Describe with AI");
  await expect(page.getByRole("region", { name: "AI fill-in" })).toContainText("1 of 3 datasets described");
  await expect(page.getByRole("main").getByRole("button", { name: "Open the datasets" })).toBeVisible();
  await accessible(page);
});
