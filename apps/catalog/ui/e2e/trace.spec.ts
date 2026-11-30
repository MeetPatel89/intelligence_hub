import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";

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
