import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { checkWaterfall } from "./waterfall";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS; // set to a directory to keep screenshots of the run pages
// A recorded assistant turn with three model calls, four tool calls (one refused) and a proposal.
const recorded = JSON.parse(readFileSync(fileURLToPath(new URL("./fixtures/assistant-run.json", import.meta.url)), "utf8"));
// A recorded Knowledge Studio interpretation of one query of two: one observation kept, one discarded.
const interpreted = JSON.parse(readFileSync(fileURLToPath(new URL("./fixtures/studio-run.json", import.meta.url)), "utf8"));

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function readable(page: Page, name: string) {
  const explorer = page.locator(".run-timeline .trace-explorer");
  const timeline = await explorer.isVisible();
  for (const width of timeline ? [1440, 1120, 390] : [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    if (timeline) {
      await expect(explorer.getByRole("button", { name: "Tree", exact: true })).toHaveAttribute("aria-pressed", "true");
      await expect(explorer.locator(".time-track")).toHaveCount(0);
      const steps = await explorer.boundingBox();
      const detail = await page.getByRole("region", { name: "Selected step" }).boundingBox();
      if (width === 390) expect(detail!.y).toBeGreaterThanOrEqual(steps!.y + steps!.height);
      else expect(detail!.x).toBeGreaterThanOrEqual(steps!.x + steps!.width);
    }
    if (shots) await page.screenshot({ path: `${shots}/${name}-${width}.png`, animations: "disabled" });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
    if (timeline) {
      const url = page.url();
      await explorer.getByRole("button", { name: "Waterfall" }).click();
      await checkWaterfall(explorer);
      await expect(page).toHaveURL(url);
      if (shots) await page.screenshot({ path: `${shots}/${name}-waterfall-${width}.png` });
      await explorer.getByRole("button", { name: "Tree", exact: true }).click();
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test("developers open the run behind an answer and an assistant reply, and find both in the list", async ({ page, request }) => {
  const domain = "run_review";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Run review" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain,
      after: { name: domain, label: "Run review", ai_context: { examples: ["producer licenses"] } } } }));
  await json(await request.post("/api/technical/publish", { headers: developer, data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const main = page.getByRole("main");

  // An answer on Ask links to its run.
  await page.goto("/#/ask");
  await page.getByLabel("Planner").selectOption("rules");
  const bar = page.locator("form.question-bar");
  await bar.getByLabel("Business question").fill("producer licenses");
  await bar.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await main.getByRole("link", { name: "Inspect run" }).click();
  await expect(page).toHaveURL(/#\/runs\/RUN-[0-9a-f]+$/);
  await expect(main.getByRole("heading", { level: 1, name: "producer licenses" })).toBeVisible();
  await expect(main.locator(".run-meta")).toContainText("Completed");
  await expect(main.locator(".run-meta")).toContainText("Answering agent");
  await expect(main.getByRole("heading", { name: "Output" })).toBeVisible();
  await expect(main.locator("pre.sql")).toContainText(/select/i);
  // The rows the person was shown are kept with the run, a page at a time.
  const result = main.getByRole("table", { name: "Result" });
  await expect(main.getByRole("heading", { name: "Result", exact: true })).toBeVisible();
  const asked = await json(await request.get(`/api/runs/${page.url().split("/").pop()}`, { headers: developer }));
  const kept: unknown[][] = asked.content[asked.meta.output.rows.$json];
  expect(kept.length).toBe(asked.meta.output.row_count);
  await expect(result.locator("tbody tr")).toHaveCount(kept.length);
  await expect(result.locator("tbody tr").first()).toContainText(String(kept[0][0]));
  await expect(main.getByRole("button", { name: "Copy result" })).toBeVisible();
  await readable(page, "run-overview");
  // A long result pages, and a run that kept only its leading rows says so.
  const long = Array.from({ length: 120 }, (_, index) => [`row ${index + 1}`, ...kept[index % kept.length].slice(1)]);
  await page.route(`**/api/runs/${asked.id}`, route => route.fulfill({ json: { ...asked,
    content: { ...asked.content, [asked.meta.output.rows.$json]: long },
    meta: { ...asked.meta, output: { ...asked.meta.output, row_count: 500, rows_kept: 120 } } } }));
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(main).toContainText("The first 120 of 500 rows were kept with this run.");
  await expect(result.locator("tbody tr")).toHaveCount(50);
  await main.getByRole("button", { name: "Next", exact: true }).click();
  await expect(main).toContainText("51–100 of 120");
  await expect(result.locator("tbody tr").first()).toContainText("row 51");
  await page.unroute(`**/api/runs/${asked.id}`);
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(result.locator("tbody tr")).toHaveCount(kept.length);

  // Every step is listed, and the selected one shows what it ran.
  await main.getByRole("link", { name: /^Timeline/ }).click();
  const steps = main.getByRole("list", { name: "Steps" });
  for (const step of ["Rank datasets", "Plan", "Compile", "Run SQL"]) await expect(steps).toContainText(step);
  await steps.getByRole("link", { name: /Run SQL/ }).click();
  const detail = main.getByRole("region", { name: "Selected step" });
  await expect(detail.getByRole("heading", { name: "Run SQL" })).toBeVisible();
  await expect(detail).toContainText("SQL run against the source (1)");
  await expect(detail.locator("pre.sql")).toContainText(/select/i);
  await readable(page, "run-timeline");
  await main.getByRole("link", { name: "Prompt" }).click();
  await expect(main).toContainText("No model was called in this run");
  await main.getByRole("link", { name: "Usage" }).click();
  await expect(main).toContainText("This run made no model or embedding calls.");
  await expect(main.getByRole("heading", { name: "Limits in force" })).toBeVisible();

  // An assistant reply links to its run too.
  await page.getByRole("button", { name: "Assistant" }).click();
  const panel = page.locator(".assistant");
  await panel.getByRole("button", { name: "explain" }).click();
  await panel.getByRole("link", { name: "Inspect run" }).click();
  await expect(main.locator(".run-meta")).toContainText("Modeling assistant");
  await expect(main.getByRole("heading", { level: 1, name: "explain" })).toBeVisible();

  // The list totals and filters the runs, and keeps its filters in the address.
  await main.getByRole("link", { name: "Agent runs" }).click();
  const table = main.getByRole("table", { name: "Agent runs" });
  await expect(table.getByRole("link", { name: "producer licenses" })).toBeVisible();
  await expect(table.getByRole("link", { name: "explain", exact: true })).toBeVisible();
  await expect(main.locator(".run-metrics")).toContainText("Median time");
  await expect(main).toContainText("Prompts and results are kept with every run.");
  if (shots) await page.screenshot({ path: `${shots}/runs-side-panel.png` });
  await page.getByRole("button", { name: "Close side panel" }).click();
  await readable(page, "runs-list");
  await page.setViewportSize({ width: 390, height: 900 });
  const input = table.getByRole("link", { name: "producer licenses" });
  const left = (await input.boundingBox())!.x;
  await main.getByRole("region", { name: "Agent runs scroll area" }).evaluate(el => { el.scrollLeft = el.scrollWidth; });
  expect((await input.boundingBox())!.x).toBeCloseTo(left, 0);
  await page.setViewportSize({ width: 1440, height: 900 });
  await main.getByLabel("Agent", { exact: true }).selectOption("assistant");
  await expect(page).toHaveURL(/agent=assistant/);
  await expect(table.getByRole("link", { name: "producer licenses" })).toHaveCount(0);
  await main.getByLabel("Search questions and messages").fill("producer");
  await expect(main).toContainText("No runs match these filters.");
  await main.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).toHaveURL(/#\/runs$/);
  // A filter chosen before the search has caught up with the typing stays.
  await main.getByLabel("Search questions and messages").fill("producer");
  await main.getByLabel("Status", { exact: true }).selectOption("ok");
  await expect(page).toHaveURL(/q=producer&status=ok/);
  await expect(table.getByRole("row")).toHaveCount(2);
  await page.reload();
  await expect(main.getByLabel("Search questions and messages")).toHaveValue("producer");
  await expect(table.getByRole("link", { name: "producer licenses" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("the sidebar gives the timeline more room without resetting the selected step or scroll", async ({ page }) => {
  let reads = 0;
  await page.route(`**/api/runs/${recorded.id}`, route => {
    reads++;
    return route.fulfill({ json: recorded });
  });
  await page.setViewportSize({ width: 1440, height: 800 });
  await page.goto(`/#/runs/${recorded.id}?tab=timeline&step=0`);
  const detail = page.getByRole("region", { name: "Selected step" });
  const nav = page.getByRole("navigation", { name: "Workspace navigation" });
  const current = nav.getByRole("link", { name: "Agent runs" });
  await expect(detail.getByRole("table", { name: "Context sections" })).toBeVisible();
  await current.scrollIntoViewIfNeeded();
  await detail.evaluate(el => { el.scrollTop = 100; });
  const top = await detail.evaluate(el => el.scrollTop);
  expect(top).toBeGreaterThan(0);
  const before = (await detail.boundingBox())!.width;
  const url = page.url();
  if (shots) await page.screenshot({ path: shots + "/sidebar-expanded.png" });
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(page.getByRole("main")).toHaveCSS("width", "1384px");
  await expect(current).toHaveAttribute("aria-current", "page");
  await expect(current).toBeInViewport();
  await expect(detail.getByRole("heading", { name: "Gathering context" })).toBeVisible();
  expect((await detail.boundingBox())!.width).toBeGreaterThan(before);
  expect(await detail.evaluate(el => el.scrollTop)).toBe(top);
  if (shots) {
    await page.mouse.move(500, 150);
    await page.screenshot({ path: shots + "/sidebar-collapsed.png" });
  }
  await current.hover();
  await expect(page.getByRole("tooltip")).toHaveText("Agent runs");
  if (shots) await page.screenshot({ path: shots + "/sidebar-tooltip.png" });
  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect(page.getByRole("main")).toHaveCSS("width", "1224px");
  await expect(page).toHaveURL(url);
  expect(await detail.evaluate(el => el.scrollTop)).toBe(top);
  expect(reads).toBe(1);
});

test("a model run shows its calls, tools, prompt and usage, and says what was not kept", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  let document = recorded;
  await page.route(`**/api/runs/${recorded.id}`, route => route.fulfill({ json: document }));
  const main = page.getByRole("main");
  await page.goto(`/#/runs/${recorded.id}`);
  await expect(main.getByRole("heading", { level: 1, name: "Draft a row meaning for the licenses dataset." })).toBeVisible();
  const totals = main.getByRole("group", { name: "Run totals" });
  await expect(totals).toContainText("tool calls · 1 failed");
  await expect(totals).toContainText("19,814");
  await expect(main.getByRole("navigation", { name: "Conversation" })).toContainText("Turn 1 of 2");
  await expect(main.getByRole("heading", { name: "What came of it" })).toBeVisible();
  await expect(main).toContainText("P-ee373141");
  await expect(main.locator(".run-reply")).toContainText("I drafted a row meaning");

  // The second model call: what was new in it, what it replied and what it asked for.
  await main.getByRole("link", { name: /^Timeline/ }).click();
  const steps = main.getByRole("list", { name: "Steps" });
  await expect(steps.getByRole("link")).toHaveCount(9);
  await expect(steps.getByRole("link", { name: /Reading a definition.*failed/ })).toBeVisible();
  const search = steps.getByRole("link", { name: /Search/ });
  await expect(search).toHaveAccessibleDescription("Nested under Gathering context");
  await expect(search.locator(".step-line.elbow")).toBeVisible();
  await search.press("Enter");
  await expect(search).toHaveAttribute("aria-current", "true");
  const selectedURL = page.url();
  await steps.getByRole("button", { name: "Collapse Gathering context" }).click();
  await expect(search).toHaveCount(0);
  await main.getByRole("button", { name: "Waterfall" }).click();
  await expect(search).toHaveCount(0);
  await steps.getByRole("button", { name: /Expand Gathering context/ }).press("Enter");
  await expect(search).toHaveAttribute("aria-current", "true");
  await main.getByRole("button", { name: "Tree", exact: true }).click();
  await expect(page).toHaveURL(selectedURL);
  await expect(main.locator(".run-step-head").getByText("Search", { exact: true })).toHaveCount(1);
  await expect(main.getByRole("region", { name: "Selected step" })).toContainText("Nested under Gathering context");
  await steps.getByRole("link", { name: /Thinking/ }).nth(1).click();
  const detail = main.getByRole("region", { name: "Selected step" });
  const inputSection = detail.getByRole("button", { name: /^Input/ });
  const outputSection = detail.getByRole("button", { name: "Output", exact: true });
  const metadata = detail.getByRole("button", { name: "Metadata", exact: true });
  await expect(inputSection).toHaveAttribute("aria-expanded", "true");
  await expect(outputSection).toHaveAttribute("aria-expanded", "true");
  await expect(metadata).toHaveAttribute("aria-expanded", "false");
  await expect(detail.locator(".json-key").last()).toBeVisible();
  await inputSection.click();
  await expect(detail.getByRole("list", { name: "Messages sent" })).toHaveCount(0);
  await expect(outputSection).toHaveAttribute("aria-expanded", "true");
  await inputSection.click();
  await metadata.click();
  await expect(detail).toContainText("served by gpt-fake-2026-10");
  await expect(detail).toContainText("5,000 cached");
  await expect(detail).toContainText("Messages sent (6)");
  await expect(detail.getByText("new in this call")).toHaveCount(3); // the three tool results; its own earlier reply is not new
  await expect(detail).toContainText("Calls propose_change");
  await metadata.click();
  await detail.evaluate(el => { el.scrollTop = 0; });
  await readable(page, "run-model-call");
  // A tool: arguments, result and the SQL it ran.
  await steps.getByRole("link", { name: /Profiling a column/ }).click();
  await metadata.click();
  await expect(detail).toContainText("profile_column");
  await expect(detail).toContainText("SQL run against the source (2)");
  await steps.getByRole("link", { name: /Gathering context/ }).click();
  await expect(detail.getByRole("table", { name: "Context sections" })).toContainText("Current user");

  await main.getByRole("link", { name: "Prompt" }).click();
  await expect(main.getByRole("heading", { name: "System prompt" })).toBeVisible();
  await expect(main.getByRole("heading", { name: /^Tools offered/ })).toContainText("14");
  await main.getByLabel("Model call").selectOption("3");
  await expect(main.getByRole("heading", { name: /^Conversation as sent/ })).toContainText("7");
  await main.getByRole("button", { name: /propose_change/ }).click();
  await expect(main).toContainText("needs_confirmation_by");
  await readable(page, "run-prompt");
  await main.getByRole("link", { name: "Usage" }).click();
  const usage = main.getByRole("table", { name: "Model and embedding calls" });
  await expect(usage.getByRole("rowheader")).toHaveCount(3);
  await expect(usage.getByRole("columnheader", { name: "Reported tokens" })).toBeVisible();
  await expect(usage.locator("tbody tr").first().getByRole("cell")).toHaveText(
    ["fake:chat", "4,933", "-277", "5,210", "0", "96", "0", "5,306", "Unpriced", "1", "0 B", "0 B"]);
  await expect(main.getByRole("heading", { name: "Context window" })).toBeVisible();
  await readable(page, "run-usage");
  await page.setViewportSize({ width: 390, height: 900 });
  const firstCall = usage.getByRole("rowheader").first();
  const callLeft = (await firstCall.boundingBox())!.x;
  await main.getByRole("region", { name: "Model and embedding calls scroll area" }).evaluate(el => { el.scrollLeft = el.scrollWidth; });
  expect((await firstCall.boundingBox())!.x).toBeCloseTo(callLeft, 0);
  await main.getByRole("link", { name: "Raw" }).click();
  await expect(main.locator("pre").first()).toContainText('"content_state": "captured"');
  await expect(main.getByRole("button", { name: "Copy stored run" })).toBeVisible();
  await readable(page, "run-raw");

  // The same run stored with capture off keeps its shape and says what is missing.
  document = { ...recorded, content: null, content_state: "off", title: null };
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(main.getByRole("heading", { level: 1, name: "Content not captured" })).toBeVisible();
  await expect(main).toContainText("Content capture was off for this run.");
  await main.getByRole("link", { name: "Prompt" }).click();
  await expect(main).toContainText("Not captured · 10,671 characters");
  await expect(main).toContainText("search_catalog");
  await main.getByRole("link", { name: /^Timeline/ }).click();
  await expect(steps.getByRole("link")).toHaveCount(9);
  await readable(page, "run-not-captured");
  document = { ...recorded, content: null, content_state: "pruned", title: null };
  await main.getByRole("button", { name: "Refresh" }).click();
  await expect(main.getByRole("heading", { level: 1 })).toHaveText("Content removed after retention");
  await expect(detail).toContainText("Removed after retention");
  await expect(detail.getByRole("button", { name: /Copy/ })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("Back reveals a deep link inside folded branches without altering the original output", async ({ page }) => {
  const output = '{ "license": 12345678901234567890, "active": true, "note": "line\\nbreak" }';
  const names = ["Plan", "Build context", "Rank datasets", "Search", "Check candidates", "Model call", "Compile"];
  const steps = names.map((name, i) => ({
    name, id: i + 1, depth: name === "Compile" ? 0 : i, kind: "step", start_ms: i, duration_ms: i < 6 ? 836 - i : 0,
    live: true, status: "ok", detail: {}, data: name === "Model call" ? { output: { $text: "body", chars: output.length } } : {},
  }));
  const run = { ...recorded, duration_ms: 836, content: { body: output }, meta: { ...recorded.meta, steps, calls: [] } };
  await page.route(`**/api/runs/${run.id}`, route => route.fulfill({ json: run }));
  await page.setViewportSize({ width: 320, height: 990 });
  const url = `/#/runs/${run.id}?tab=timeline&step=6`;
  await page.goto(url);
  const tree = page.getByRole("list", { name: "Steps" });
  const selected = tree.getByRole("link", { name: /Model call/ });
  const detail = page.getByRole("region", { name: "Selected step" });
  await expect(selected).toHaveAttribute("aria-current", "true");
  await expect(selected).toHaveAccessibleDescription("Nested under Check candidates");
  await expect(selected.locator(".step-line")).toHaveCount(5);
  await expect(detail.locator(".json-literal").first()).toHaveText("12345678901234567890");
  expect(await detail.locator("pre").textContent()).toBe(output);
  await tree.getByRole("button", { name: "Collapse Search" }).click();
  await expect(selected).toHaveCount(0);
  await expect(detail.getByRole("heading", { name: "Model call" })).toBeVisible();
  await tree.getByRole("button", { name: "Collapse Plan" }).click();
  await expect(tree.getByRole("link")).toHaveCount(2);
  await tree.getByRole("link", { name: /Compile/ }).click();
  await expect(detail.getByRole("heading", { name: "Compile" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(url);
  await expect(selected).toHaveAttribute("aria-current", "true");
  for (const mode of ["Tree", "Waterfall"]) {
    await page.getByRole("button", { name: mode, exact: true }).click();
    await expect(page.getByRole("button", { name: mode, exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(selected).toBeInViewport({ ratio: 1 });
    if (shots) await page.locator(".run-timeline").screenshot({ path: `${shots}/deep-${mode}.png` });
    expect(await tree.evaluate(el => el.parentElement!.clientHeight)).toBeGreaterThan(200);
    expect(await tree.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
    const title = await selected.locator(".step-title").boundingBox();
    expect(title!.height).toBeLessThan(45); // No more than two lines even at five levels.
  }
});

test("a question the catalog cannot answer is declined with questions it can, and recorded as unanswered", async ({ page, request }) => {
  const domain = "decline_review";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Decline review" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain,
      after: { name: domain, label: "Decline review", ai_context: { examples: ["producer licenses"] } } } }));
  await json(await request.post("/api/technical/publish", { headers: developer, data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const main = page.getByRole("main");
  await page.goto("/#/ask");
  await page.getByLabel("Planner").selectOption("rules");
  const bar = page.locator("form.question-bar");
  await bar.getByLabel("Business question").fill("What is the weather in Paris tomorrow?");
  await bar.getByRole("button", { name: "Ask" }).click();
  await expect(main.getByRole("alert")).toContainText("Nothing in the question matches the Decline review catalog.");
  await expect(main.getByRole("heading", { name: /^Result:/ })).toHaveCount(0);
  const offered = main.getByRole("region", { name: "Questions this catalog answers" });
  await expect(offered.getByRole("button", { name: "producer licenses" })).toBeVisible();
  await readable(page, "ask-declined");
  // An offered question is asked as the next turn.
  await offered.getByRole("button", { name: "producer licenses" }).click();
  await expect(main.getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await main.getByRole("link", { name: "Inspect run" }).first().click();
  await expect(main.locator(".run-meta")).toContainText("Unanswered");
  await expect(main).toContainText("Nothing in the catalog answers the question");
  await main.getByRole("link", { name: /^Timeline/ }).click();
  await expect(main.getByRole("list", { name: "Steps" })).toContainText("Declined");
});

test("a Knowledge Studio run shows the query, what the model proposed and what was discarded", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route(`**/api/runs/${interpreted.id}`, route => route.fulfill({ json: interpreted }));
  const main = page.getByRole("main");
  await page.goto(`/#/runs/${interpreted.id}`);
  await expect(main.getByRole("heading", { level: 1, name: "List the Georgia license numbers" })).toBeVisible();
  await expect(main.locator(".run-meta")).toContainText("Knowledge Studio");
  const session = main.getByRole("navigation", { name: "Knowledge Studio session" });
  await expect(session).toContainText("Run 1 of 2 in this Knowledge Studio session");
  await expect(session.getByRole("link", { name: "Open the session" })).toHaveAttribute("href", `#/studio/${interpreted.session_id}`);
  await expect(session.getByRole("link", { name: "All runs" })).toHaveAttribute("href", `#/runs?session=${interpreted.session_id}`);
  await expect(main.locator("pre.sql")).toContainText("LIC_JURIS_ID_C = 'GA'");
  await expect(main).toContainText("Interpret a query");
  await expect(main).toContainText("inferred partial");
  await expect(main.locator(".run-observation")).toHaveCount(1);
  await expect(main.locator(".run-observation")).toContainText("A license issued by the state of Georgia.");
  await expect(main).toContainText("Unknown target contract");
  await expect(main).toContainText("Background task");
  await readable(page, "studio-run-overview");

  await main.getByRole("link", { name: /^Timeline/ }).click();
  const steps = main.getByRole("list", { name: "Steps" });
  for (const step of ["Analyze SQL", "Find approved definitions", "Interpret query", "Observation discarded", "Find similar concepts"])
    await expect(steps).toContainText(step);
  await steps.getByRole("link", { name: /Observation discarded/ }).click();
  const detail = main.getByRole("region", { name: "Selected step" });
  await expect(detail).toContainText("Issuing state");
  await expect(detail).toContainText("Unknown target contract");
  await steps.getByRole("link", { name: /Interpret query/ }).click();
  await expect(detail).toContainText("Messages sent (2)");
  await readable(page, "studio-run-timeline");
  await main.getByRole("link", { name: "Prompt" }).click();
  await expect(main.getByRole("heading", { name: "System prompt" })).toBeVisible();
  await expect(main).toContainText("tentative business interpretations");

  // The list offers Knowledge Studio among the agents and names a Studio session filter for what it is.
  await page.goto(`/#/runs?session=${interpreted.session_id}`);
  await expect(main).toContainText("One Knowledge Studio session");
  await main.getByLabel("Agent", { exact: true }).selectOption("studio");
  await expect(page).toHaveURL(/agent=studio/);
  expect(errors).toEqual([]);
});

for (const role of ["business_owner", "viewer"]) {
  test(`agent runs are closed to a ${role.replace("_", " ")}`, async ({ page, request }) => {
    await page.addInitScript(role => localStorage.setItem("user", JSON.stringify({ name: "p.other", role })), role);
    const refused = await request.get("/api/runs", { headers: { "X-User": "p.other", "X-Role": role } });
    expect(refused.status()).toBe(403);
    await page.goto("/#/ask");
    await expect(page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Ask", exact: true })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Agent runs" })).toHaveCount(0);
    for (const path of ["runs", "runs/RUN-anything"]) {
      await page.goto(`/#/${path}`);
      await expect(page.getByRole("main")).toContainText("Agent runs are open to developers and reviewers.");
    }
    await expect(page.locator(".toast")).toHaveCount(0);
  });
}

test("an investigation shows what it was about, the files it was given and what each statement cites", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("user", JSON.stringify({ name: "j.doe", role: "developer" })));
  const text = (key: string, value: string) => ({ $text: key, chars: value.length });
  const content: Record<string, string> = { q: "What counts as an active license?", a: "A license counts when its status code is A.",
    b: "Suspended licenses are excluded by policy 7.", c: "Code S appears in the data, and nothing explains it." };
  const body = (key: string) => text(key, content[key]);
  const run = { ...recorded, id: "RUN-investigated", agent: "investigation", title: content.q, change_set_id: null, session_id: null, session: [],
    content: { ...recorded.content, ...content }, feedback: { corrections: [], proposals: [], questions: [] },
    meta: { ...recorded.meta, facts: { statements: 2, verified: 1, open_points: 1, reads: 1 },
      input: { text: body("q"), ref: "metric:active_licenses", label: "Active licenses",
        files: { name: "github.example.com/data/agent-files", id: "65f03b9225fb85244565ccd6b0aa391eb71675b4", names: [".github/agents/steward.agent.md"] } },
      output: { statements: [{ text: body("a"), names: ["metric:active_licenses"], verified: true }, { text: body("b"), names: ["policy:7"], verified: false }],
        open_points: [{ text: body("c"), ref: "dataset:licenses/fields/status", kind: "codes" }] } } };
  await page.route(`**/api/runs/${run.id}`, route => route.fulfill({ json: run }));
  await page.goto(`/#/runs/${run.id}`);
  const main = page.getByRole("main");
  await expect(main.getByRole("heading", { level: 1 })).toHaveText(content.q);
  await expect(main.getByRole("link", { name: "Active licenses" })).toHaveAttribute("href", "#/metrics/active_licenses");
  await expect(main).toContainText("github.example.com/data/agent-files at 65f03b9225");
  await expect(main).toContainText(".github/agents/steward.agent.md");
  await expect(main.getByRole("listitem").filter({ hasText: content.a })).not.toContainText("Not verified");
  await expect(main.getByRole("listitem").filter({ hasText: content.b })).toContainText("policy:7 Not verified");
  await expect(main.getByRole("listitem").filter({ hasText: content.c })).toContainText("dataset:licenses/fields/status");
  await expect(main).not.toContainText("ended without an output");
  await readable(page, "run-investigation");
});
