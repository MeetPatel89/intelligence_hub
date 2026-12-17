import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";
import { checkWaterfall } from "./waterfall";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS; // set to a directory to keep screenshots of the trace

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function ask(page: Page, question: string) {
  const bar = page.locator("form.question-bar");
  await bar.getByLabel("Business question").fill(question);
  await bar.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByRole("heading", { name: /^Result:/ })).toBeVisible();
}

test("developers see a trace of retrieval, planning and usage; business owners do not", async ({ page, request }) => {
  const domain = "trace_review";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Trace review" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Trace review" } } }));
  await json(await request.post("/api/technical/publish", { headers: developer, data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));

  await page.goto("/#/verify");
  await page.getByLabel("Planner").selectOption("rules");
  await page.getByRole("checkbox", { name: "Trace" }).check();
  await ask(page, "producer licenses");
  const trace = page.getByRole("region", { name: "Developer trace" });
  const toggle = trace.getByRole("button", { name: /^Trace/ });
  await expect(toggle).toContainText("0 model calls");
  await expect(toggle).toContainText("lexical retrieval");
  await toggle.click();
  const steps = trace.getByRole("table", { name: "Answer steps" });
  for (const step of ["Rank datasets", "Plan", "Compile", "Run SQL"]) await expect(steps).toContainText(step);
  await expect(trace.getByRole("table", { name: "datasets candidates" })).toContainText("chosen");
  if (shots) await trace.screenshot({ path: `${shots}/trace-retrieval.png` });
  await trace.getByRole("button", { name: "Context" }).click();
  await expect(trace).toContainText("The rule-based planner answered");
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    if (shots) await trace.screenshot({ path: `${shots}/trace-${width}.png` });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // The open trace, the tab and the choices survive a reload.
  await page.reload();
  await expect(page.getByLabel("Planner")).toHaveValue("rules");
  await ask(page, "producer licenses");
  await expect(page.getByRole("region", { name: "Developer trace" }).getByRole("button", { name: /^Trace/ }))
    .toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("region", { name: "Developer trace" })).toContainText("The rule-based planner answered");

  // A business owner gets the answer without planner choices or a trace.
  await page.locator(".user-select").selectOption("a.patel");
  await ask(page, "producer licenses");
  await expect(page.getByLabel("Planner")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Developer trace" })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("an answer shows nested search, planning and summary work on the same time scale", async ({ page }) => {
  const step = (name: string, start_ms: number, duration_ms: number, depth = 0, detail = {}) =>
    ({ name, start_ms, duration_ms, depth, detail, status: "ok" });
  const spans = [
    step("Match verified queries", 12, 0, 0, { outcome: "none" }),
    step("Rank datasets", 12, 536, 0, { chosen: "producer_licenses" }),
    step("Search", 13, 535, 1, { documents: 15, mode: "hybrid", hits: 15 }),
    step("Plan", 548, 1200, 0, { planner: "llm" }), step("Model call", 549, 1199, 1, { attempt: 1 }),
    step("Compile", 1748, 2.3), step("Run SQL", 1751, 268, 0, { dialect: "tsql", rows: 1 }),
    step("Summarizing the result", 2020, 4380, 0, { queries: 0, follow_ups: 3 }),
    step("Writing the summary", 2100, 4300, 1, { attempt: 1 }),
  ];
  const question = "Get me counts of active licenses";
  const call = { operation: "chat", model: "example", method: "tokenizer", factor: 1, usage_source: "reported", attempts: 1 };
  const answer = {
    question, run_id: "RUN-test", planner: "llm", model_version: 1, grain: "a single count",
    columns: ["Count"], rows: [[953]], row_count: 1, sql: "SELECT COUNT(*) FROM licenses WHERE status = ?", params: [7013],
    steps: [{ text: "Start from Producer Licenses" }, { text: "Where License status is 7013" }, { text: "Count rows" }],
    notes: ["Planned by LLM and validated by the compiler."],
    summary: { status: "ok", text: "There are 953 producer licenses with active status.", highlights: ["953 active licenses"],
      context: ["The catalog maps active to status code 7013."], follow_ups: ["How many are in each jurisdiction?"] },
    trace: { duration_ms: 6400, spans, planner: { used: "llm" },
      retrieval: [{ purpose: "datasets", mode: "hybrid", warnings: [], reason: "Producer Licenses is the best catalog match.",
        candidates: [{ label: "Producer Licenses", ref: "dataset:producer_licenses", score: 1, lexical: 2.414, vector: .484, chosen: true }] }],
      usage: { execution_tokens: 2858, cost_micro_usd: 441, calls: [
        { ...call, id: 1, operation: "embedding", execution_tokens: 6 }, { ...call, id: 2, execution_tokens: 1120 },
        { ...call, id: 3, execution_tokens: 1732 },
      ] } },
  };
  await page.route("**/api/ask", route => route.fulfill({ json: answer }));
  await page.goto("/#/verify");
  await page.getByRole("checkbox", { name: "Trace" }).check();
  await ask(page, question);
  const trace = page.getByRole("region", { name: "Developer trace" });
  await expect(page.getByRole("link", { name: "Inspect run" })).toHaveCount(1);
  await expect(trace.getByRole("link", { name: "Inspect run" })).toHaveAttribute("href", "#/runs/RUN-test");
  await trace.getByRole("button", { name: /^Trace/ }).click();
  await expect(trace.getByText("2 model calls", { exact: true })).toHaveCount(1);
  await expect(trace.locator(".time-track.group")).toHaveCount(3);
  for (const [child, parent] of [["Search", "Rank datasets"], ["Model call", "Plan"], ["Writing the summary", "Summarizing the result"]]) {
    const row = trace.getByRole("row").filter({ has: page.getByText(child, { exact: true }) });
    await expect(row).toContainText(`Nested under ${parent}`);
    await expect(row.locator(".step-line.elbow")).toBeVisible();
  }
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 1600 });
    await checkWaterfall(trace);
    expect(await trace.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    if (shots) {
      await page.setViewportSize({ width, height: 2600 });
      await page.locator(".chat-turn.assistant").screenshot({ path: `${shots}/answer-${width}.png` });
    }
  }
  await trace.getByRole("button", { name: "Model calls", exact: true }).click();
  await expect(trace.getByRole("button", { name: /Embedding call 1/ })).toBeVisible();
  await expect(trace.getByRole("button", { name: /Model call 3/ })).toBeVisible();
  await page.getByRole("button", { name: /^SQL/ }).click();
  await expect(page.locator("pre.sql")).toHaveText(answer.sql);
  await expect(page.getByRole("button", { name: "Copy SQL" })).toBeVisible();
  await page.getByRole("button", { name: "Report a problem with step 2" }).click();
  await expect(page.getByRole("dialog")).toContainText("Where License status is 7013");
});
