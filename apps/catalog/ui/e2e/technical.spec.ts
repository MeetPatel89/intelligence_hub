import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type APIResponse, type Page, type Route } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const reviewer = { "X-User": "r.kim", "X-Role": "reviewer" };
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

/** A published domain with nothing in it, as people have one before any table of it is a dataset. */
async function domainOf(request: APIRequestContext, name: string, label: string) {
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: label } }));
  const { proposal } = await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: name, after: { name, label } } }));
  await json(await request.post(`/api/proposals/${proposal.id}/decide`, { headers: reviewer, data: { decision: "accept" } }));
  await json(await request.post(`/api/changesets/${cs}/publish`, { headers: reviewer, data: {} }));
}

const tables = (page: Page) => page.getByRole("complementary", { name: "Source tables" });
const selection = (page: Page) => page.getByRole("region", { name: "Selected tables" });

test("tables are ticked and published together, and what nobody reviewed says so", async ({ page, request }) => {
  const domain = "onboarded_together";
  await domainOf(request, domain, "Onboarded together");
  await page.addInitScript(domain => {
    localStorage.removeItem("local.csId");
    localStorage.setItem("local.domain", domain);
  }, domain);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const toast = (text: string) => page.getByRole("status").filter({ hasText: text });

  await page.goto("/#/technical");
  const list = tables(page);
  await expect(list.getByRole("checkbox")).toHaveCount(4);
  await expect(selection(page)).toHaveCount(0);

  // Tick one, then another with Shift held: the tables between them follow.
  await list.getByRole("checkbox", { name: "Select PRODUCER_KEY" }).check();
  await expect(selection(page)).toContainText("1 selected");
  await expect(selection(page).getByRole("button", { name: "Create 1 dataset…" })).toBeVisible();
  await list.getByRole("checkbox", { name: "Select PRODUCER_LOA" }).click({ modifiers: ["Shift"] });
  await expect(selection(page)).toContainText("3 selected");
  await expect(list.getByRole("checkbox", { name: "Select PRODUCER_LICENSES" })).toBeChecked();
  await selection(page).getByRole("button", { name: "Clear" }).click();
  await expect(selection(page)).toHaveCount(0);
  await expect(list.getByRole("checkbox", { checked: true })).toHaveCount(0);

  // Every table that matches a search is ticked at once, and stays ticked when the search changes.
  await list.getByRole("searchbox", { name: "Filter tables" }).fill("loa");
  await expect(list.getByRole("checkbox")).toHaveCount(2);
  await list.getByRole("button", { name: "Select all that match" }).click();
  await expect(selection(page)).toContainText("2 selected");
  await list.getByRole("searchbox", { name: "Filter tables" }).fill("");
  await expect(list.getByRole("checkbox")).toHaveCount(4);
  await expect(list.getByRole("checkbox", { checked: true })).toHaveCount(2);
  await expect(list.getByRole("checkbox", { name: "Select PRODUCER_LOA" })).toBeChecked();
  await expect(list.getByRole("checkbox", { name: "Select RegEd_LOA_Codes_Licenses" })).toBeChecked();
  // The table open on the right is still one table, made a draft and edited by itself.
  await expect(page.getByRole("button", { name: "Create draft dataset", exact: true })).toBeVisible();
  // It is marked by the fill of its whole row, the box included, and by no line between the two.
  const open = list.locator('[aria-current="true"]');
  await expect(open).toHaveCSS("border-left-width", "0px");
  expect(await open.evaluate(node => getComputedStyle(node.closest("li")!).backgroundColor)).not.toBe("rgba(0, 0, 0, 0)");
  await shot(page, "tables-selected");
  await accessible(page, ".catalog-list");

  // The dialog says what publishing them would do before anything is written.
  await selection(page).getByRole("button", { name: "Create 2 datasets…" }).click();
  const dialog = page.getByRole("dialog", { name: "Create datasets from 2 tables" });
  const does = dialog.getByRole("region", { name: "What this does" });
  await expect(does).toContainText(/Creates 2 datasets and \d+ fields in Onboarded together\./);
  await expect(does).toContainText("no row of data is read");
  await expect(does).toContainText("2 datasets have no relationship");
  const when = dialog.getByRole("group", { name: "When they are created" });
  const now = when.getByRole("radio", { name: "Publish now" });
  await expect(now).toBeChecked();
  await expect(now).toHaveAccessibleDescription(/\d+ definitions are marked.*Unreviewed.*until a person confirms them/s);
  await expect(when.getByRole("radio", { name: "Review first" })).toHaveAccessibleDescription(/draft datasets in a new change set/);
  // No model is configured, and the choice to fill gaps says so.
  const fill = dialog.getByRole("group", { name: "Fill gaps with AI" }).getByRole("checkbox", { name: "Have a model write labels and descriptions" });
  await expect(fill).toBeDisabled();
  await expect(fill).toHaveAccessibleDescription(/No chat model is configured/);
  await expect(dialog).toContainText(/Publishes a new catalog version at once, with \d+ definitions marked unreviewed\./);
  await shot(page, "tables-dialog");
  await accessible(page, "dialog");
  expect((await json(await request.get("/api/model", { headers: developer }))).elements.dataset.producer_loa?.domain).not.toBe(domain);

  // Review first says where the drafts would go, and nothing is written by choosing.
  await when.getByText("Review first", { exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Add 2 drafts for review" })).toBeEnabled();
  await expect(dialog).toContainText("Leaves one change set of draft datasets for a reviewer. Nothing is published.");
  await when.getByText("Publish now", { exact: true }).click();
  // Escape closes it with the selection kept.
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(selection(page)).toContainText("2 selected");

  // Publish: one step, and the page that opens says what was made and that nobody has reviewed it.
  await selection(page).getByRole("button", { name: "Create 2 datasets…" }).click();
  await dialog.getByRole("button", { name: "Publish 2 datasets" }).click();
  await expect(page).toHaveURL(/#\/technical\/published\/IMP-.+/);
  await expect(toast("2 datasets published as v")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Tables published together" })).toBeVisible();
  const made = page.getByRole("region", { name: "What publishing the tables made" });
  await expect(made).toContainText("Your datasets are ready to use");
  await expect(made).toContainText(/Created 2 datasets and \d+ fields\./);
  await expect(made).toContainText(/\d+ definitions are published and marked Unreviewed\./);
  await expect(page.getByRole("list", { name: "Steps of an import" })).toHaveCount(0);
  await shot(page, "tables-done");
  await accessible(page);

  // Each definition reads as unreviewed, named from the source, and is recorded as one import.
  const index = await json(await request.get("/api/model", { headers: developer }));
  const loa = Object.values<any>(index.elements.dataset).find(one => one.domain === domain && one.source === "PRODUCER_LOA");
  const mark = index.certifications[`dataset:${loa.name}`];
  expect([mark.state, mark.unreviewed.origin]).toEqual(["unreviewed", "source"]);
  const { imports } = await json(await request.get("/api/dictionary/imports?kind=tables", { headers: developer }));
  expect(imports[0].summary.made).toContain(loa.name);

  // Back in the Technical catalog both read as published and can no longer be ticked.
  await made.getByRole("button", { name: "Publish more tables" }).click();
  await expect(page).toHaveURL(/#\/technical$/);
  await expect(tables(page).getByRole("checkbox", { name: "PRODUCER_LOA already has a dataset" })).toBeDisabled();
  await expect(tables(page).getByRole("checkbox", { name: "RegEd_LOA_Codes_Licenses already has a dataset" })).toBeDisabled();
  await expect(tables(page).getByRole("checkbox", { name: "Select PRODUCER_KEY" })).toBeEnabled();
  await expect(selection(page)).toHaveCount(0);
  // Select all now ticks the two that are left.
  await tables(page).getByRole("button", { name: "Select all", exact: true }).click();
  await expect(selection(page)).toContainText("2 selected");
  expect(errors).toEqual([]);
});

test("someone who may not publish at once adds the tables as drafts to the change set they work in", async ({ page, request }) => {
  const domain = "onboarded_for_review";
  await domainOf(request, domain, "Onboarded for review");
  const { id: cs } = await json(await request.post("/api/changesets", { headers: { "X-User": "a.patel", "X-Role": "business_owner" },
    data: { title: "Tables for review" } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  await page.goto("/#/technical");
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("a.patel");
  const list = tables(page);
  await list.getByRole("checkbox", { name: "Select PRODUCER_KEY" }).check();
  await list.getByRole("checkbox", { name: "Select PRODUCER_LICENSES" }).check();
  await selection(page).getByRole("button", { name: "Create 2 datasets…" }).click();
  const dialog = page.getByRole("dialog", { name: "Create datasets from 2 tables" });
  const when = dialog.getByRole("group", { name: "When they are created" });
  // Publishing at once is for developers and reviewers: the choice says so, and the other one is made.
  await expect(when.getByRole("radio", { name: "Publish now" })).toBeDisabled();
  await expect(when.getByRole("radio", { name: "Publish now" })).toHaveAccessibleDescription(/Publishing tables at once is for developers and reviewers/);
  await expect(when.getByRole("radio", { name: "Review first" })).toBeChecked();
  await expect(when.getByRole("radio", { name: "Review first" })).toHaveAccessibleDescription(new RegExp(`${cs}, the change set you are working in`));
  await expect(dialog).toContainText(`Adds 2 draft datasets to ${cs}. Nothing is published.`);
  await shot(page, "tables-review");
  await accessible(page, "dialog");
  await dialog.getByRole("button", { name: "Add 2 drafts for review" }).click();
  await expect(page).toHaveURL(new RegExp(`#/changesets/${cs}`));
  const review = await json(await request.get(`/api/changesets/${cs}`, { headers: developer }));
  expect(review.proposals.map((p: any) => [p.kind, p.status, p.channel, p.author])).toEqual([
    ["dataset", "pending", "technical", "a.patel"], ["dataset", "pending", "technical", "a.patel"]]);
  // In the Technical catalog they read as drafts of that change set.
  await page.goto("/#/technical");
  await expect(tables(page).getByRole("checkbox", { name: "PRODUCER_KEY already has a dataset" })).toBeDisabled();
  await expect(tables(page).getByRole("img", { name: /^Draft dataset / })).toHaveCount(2);
});

test("tables are added together as drafts to a domain that is itself a draft", async ({ page, request }) => {
  const label = "Appointments in draft";
  const domains = page.getByRole("combobox", { name: "Domain", exact: true });
  await page.goto("/#/home");
  await domains.selectOption("__new__");
  const naming = page.getByRole("dialog", { name: "New domain" });
  await naming.getByRole("textbox", { name: "Name of the new domain" }).fill(label);
  await naming.getByRole("button", { name: "Create" }).click();
  await expect(domains.locator("option:checked")).toHaveText(`${label} (draft)`);
  const cs = await page.getByRole("combobox", { name: "Change set", exact: true }).inputValue();
  expect(cs).toMatch(/^CS-/);

  const technical = page.getByRole("navigation").getByRole("link", { name: "Technical catalog" }).first();
  await technical.click();
  await tables(page).getByRole("checkbox", { name: "Select PRODUCER_KEY" }).check();
  await tables(page).getByRole("checkbox", { name: "Select PRODUCER_LOA" }).check();
  await selection(page).getByRole("button", { name: "Create 2 datasets…" }).click();
  const dialog = page.getByRole("dialog", { name: "Create datasets from 2 tables" });
  const now = dialog.getByRole("radio", { name: "Publish now" });
  // Nothing can be published into a draft: the choice says so, and the drafts are what the dialog offers.
  await expect(now).toBeDisabled();
  await expect(now).toHaveAccessibleDescription(new RegExp(`${label} is still a draft in ${cs}, so its tables are added there as drafts`));
  await expect(dialog.getByRole("radio", { name: "Review first" })).toBeChecked();
  await expect(dialog).toContainText(`Adds 2 draft datasets to ${cs}. Nothing is published.`);
  await shot(page, "tables-draft-domain");
  await accessible(page, "dialog");
  await dialog.getByRole("button", { name: "Add 2 drafts for review" }).click();
  await expect(page).toHaveURL(new RegExp(`#/changesets/${cs}`));
  const { proposals } = await json(await request.get(`/api/changesets/${cs}`, { headers: developer }));
  expect(proposals.map((p: any) => [p.kind, p.status, p.author])).toEqual([
    ["domain", "pending", "j.doe"], ["dataset", "pending", "j.doe"], ["dataset", "pending", "j.doe"]]);

  // They are accepted in one step, once the page has said what that covers. It publishes nothing.
  const main = page.getByRole("main");
  await expect(main.getByText("3 proposals to decide")).toBeVisible();
  await shot(page, "accept-all");
  await main.getByRole("button", { name: "Accept all 3…" }).click();
  const accepting = page.getByRole("dialog", { name: "Accept 3 proposals?" });
  await expect(accepting).toContainText("They cover 1 domain and 2 datasets. Accepting publishes nothing");
  await shot(page, "accept-all-dialog");
  await accessible(page, "dialog");
  await accepting.getByRole("button", { name: "Accept 3" }).click();
  await expect(main.getByRole("button", { name: "Reopen" })).toHaveCount(3);
  await expect(main.getByRole("button", { name: /^Accept/ })).toHaveCount(0);

  // Once a reviewer published them, the domain takes tables at once.
  await json(await request.post(`/api/changesets/${cs}/publish`, { headers: reviewer, data: { waiver: "Checked by the browser suite" } }));
  await page.reload();
  await expect(domains.locator("option:checked")).toHaveText(label);
  await technical.click();
  await tables(page).getByRole("checkbox", { name: "Select PRODUCER_LICENSES" }).check();
  await selection(page).getByRole("button", { name: "Create 1 dataset…" }).click();
  await expect(page.getByRole("dialog", { name: "Create a dataset from 1 table" }).getByRole("radio", { name: "Publish now" })).toBeChecked();
});

// What having a model write the missing text would take, as the server says it when a chat model is configured.
const estimate = { available: true, model: "fake:chat", datasets: 2, definitions: 9, attributes: 30, calls: 2, input_tokens: 2400,
  output_tokens: 900, cost_micro_usd: 3100, budget: { max_model_calls: 1000, max_cost_micro_usd: null }, goes: 1 };

test("with a model, publishing tables offers to fill their gaps and its work is followed from the page that opens", async ({ page, request }) => {
  const domain = "onboarded_with_a_model";
  await domainOf(request, domain, "Onboarded with a model");
  await page.addInitScript(domain => {
    localStorage.removeItem("local.csId");
    localStorage.setItem("local.domain", domain);
  }, domain);
  // The fixture has no chat model. The page is told there is one and what a fill-in would take; publishing is
  // answered here too, so nothing is written and no model is needed.
  const told = async (route: Route, change: (body: any) => unknown) => {
    const response = await route.fetch({ headers: { ...route.request().headers(), accept: "application/json" } });
    await route.fulfill({ response, json: change(await response.json()) });
  };
  await page.route("**/api/status", route => told(route, body => ({ ...body, llm: { ...body.llm, configured: true } })));
  const later = { available: false, reason: "A model fills gaps in what is published. With “Review first”, use “Describe with AI” on a dataset or a domain once it is." };
  await page.route("**/api/technical/datasets/check", route => told(route, body => ({ ...body, fill: body.options.publish ? estimate : later })));
  const kept = {
    id: "IMP-tables", kind: "tables", title: "PRODUCER_KEY and PRODUCER_LOA", created_by: "j.doe", created_at: "2026-12-01T10:00:00+00:00",
    options: { domain, tables: 2, publish: true, fill: true }, change_set_id: "CS-DEMO", version: 3, beat_at: null, fill_state: "running",
    summary: { create: { dataset: 2, field: 4 }, update: {}, unchanged: 0, unreviewed: 6, held: 0, held_change_set: null, removed: 0, domains: [domain],
      datasets: 2, made: ["producer_key", "producer_loa"], skipped: 0, issues: { errors: 0, warnings: 0 }, matched: { tables: 2, of: 2, columns: 0, columns_of: 0 } },
    fill: { total: 2, done: 1, written: 12, waiting: 0, unknown: 0, discarded: 0, superseded: 0, failed: 0, calls: 1, tokens: 1500, cost_micro_usd: 900,
      model: "fake:chat", versions: [], left: null, reason: null, held_change_set: null },
  };
  const sent: any[] = [];
  await page.route("**/api/technical/datasets", route => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { import: kept, change_set: "CS-DEMO", version: 3, staged: 2, held_change_set: null, held: 0, nothing: false,
      datasets: kept.summary.made, issues: { items: [], errors: 0, warnings: 0 } } });
  });
  await page.route("**/api/dictionary/imports/IMP-tables", route => route.fulfill({ json: kept }));

  await page.goto("/#/technical");
  await tables(page).getByRole("checkbox", { name: "Select PRODUCER_KEY" }).check();
  await tables(page).getByRole("checkbox", { name: "Select PRODUCER_LOA" }).check();
  await selection(page).getByRole("button", { name: "Create 2 datasets…" }).click();
  const dialog = page.getByRole("dialog", { name: "Create datasets from 2 tables" });
  const fill = dialog.getByRole("group", { name: "Fill gaps with AI" }).getByRole("checkbox", { name: "Have a model write labels and descriptions" });
  // Tables picked this way have no text at all, so the model's help is on unless it is turned off.
  await expect(fill).toBeChecked();
  await expect(fill).toHaveAccessibleDescription(
    /30 texts for 9 definitions in 2 datasets.*About 2 model calls and 3,300 tokens to fake:chat, about \$0\.0031.*never sent rows of data.*can be wrong/s);
  await expect(dialog).toContainText("Then a model writes 30 missing texts in the background.");
  await shot(page, "tables-fill-choice");
  await accessible(page, "dialog");
  // Left for review there is nothing published for a model to fill, and the choice says so.
  await dialog.getByRole("group", { name: "When they are created" }).getByText("Review first", { exact: true }).click();
  await expect(fill).toBeDisabled();
  await expect(fill).toHaveAccessibleDescription(/Review first/);
  await expect(dialog).not.toContainText("a model writes");
  await dialog.getByRole("group", { name: "When they are created" }).getByText("Publish now", { exact: true }).click();
  await expect(fill).toBeChecked();

  await dialog.getByRole("button", { name: "Publish 2 datasets" }).click();
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ tables: ["PRODUCER_KEY", "PRODUCER_LOA"], domain, publish: "now", fill: true, cs_id: null });
  expect(sent[0].token).toBeTruthy();
  // The page that opens follows the model's work, under the Technical catalog where the tables were picked.
  await expect(page).toHaveURL(/#\/technical\/published\/IMP-tables$/);
  await expect(page.getByRole("navigation").getByRole("link", { name: "Technical catalog" }).first()).toHaveAttribute("aria-current", "page");
  const work = page.getByRole("region", { name: "AI fill-in" });
  await expect(work).toContainText("At work");
  await expect(work).toContainText("1 of 2 datasets described");
  await shot(page, "tables-fill-running");
  await accessible(page);
});
