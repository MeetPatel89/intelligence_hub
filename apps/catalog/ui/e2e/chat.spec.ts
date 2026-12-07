import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const answer = (question: string, rows: unknown[][], extra: object = {}) => ({
  question, planner: "rules", model_version: 1, notes: [], overrides: [], steps: [{ kind: "start", text: "Start from Licenses" }],
  routing: { decision: "catalog", chosen: null, reason: "No approved question matched" }, grain: "one license",
  sql: "SELECT 1", params: [], columns: [{ key: "n", label: "Licenses" }], rows, row_count: rows.length, truncated: false, ...extra,
});
const reply = (text: string) => ({ reply: text, context_sections: [], tool_log: [], proposals: [], questions: [] });

async function openVerify(page: Page) {
  await page.goto("/#/verify");
  const bar = page.locator("form.question-bar");
  const box = bar.getByLabel("Business question");
  await expect(box).toBeVisible();
  return { bar, box, turns: page.locator(".chat-turn.assistant"), results: page.getByRole("heading", { name: /^Result:/ }) };
}

async function openAssistant(page: Page) {
  await page.goto("/#/home");
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  return { panel, box: panel.getByRole("textbox", { name: "Message to assistant" }),
    log: panel.getByRole("log", { name: "Assistant conversation" }) };
}

test("Verify keeps each question and answer, and refines an answer where it stands", async ({ page }) => {
  const asked: any[] = [];
  await page.route("**/api/ask", async route => {
    const body = route.request().postDataJSON();
    asked.push(body);
    if (body.question === "second" && !body.route) return route.fulfill({ json: {
      question: "second", error: "Close to an approved question", routing: null,
      suggestions: [{ name: "approved", question: "An approved wording", label: "Approved", why: "Shares 2 terms", inputs: [] }],
    } });
    await route.fulfill({ json: answer(body.question, [[asked.length]]) });
  });
  const { bar, box, turns, results } = await openVerify(page);
  await expect(page.getByRole("heading", { name: "Ask a business question" })).toBeVisible();

  // Enter sends; Shift+Enter starts a new line and the box clears once the question is asked.
  await box.fill("first");
  await box.press("Shift+Enter");
  await expect(box).toHaveValue("first\n");
  await box.press("Enter");
  await expect(results).toHaveCount(1);
  await expect(box).toHaveValue("");
  await expect(page.getByRole("heading", { name: "Ask a business question" })).toHaveCount(0);
  await box.fill("second");
  await bar.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByRole("region", { name: "Did you mean…" })).toBeVisible();
  await box.fill("third");
  await box.press("Enter");
  await expect(results).toHaveCount(2);
  await expect(turns).toHaveCount(3);
  // Each question is asked on its own: no earlier turn is sent along.
  expect(asked.map(body => body.question)).toEqual(["first", "second", "third"]);
  expect(asked.every(body => !("messages" in body))).toBe(true);

  // Declining the suggestions answers the second question in its own turn.
  await turns.nth(1).getByRole("button", { name: "None of these, answer from the catalog" }).click();
  await expect(turns.nth(1).getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await expect(turns).toHaveCount(3);
  expect(asked.at(-1)).toMatchObject({ question: "second", route: "catalog" });

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 960 });

  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(turns).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Ask a business question" })).toBeVisible();
});

test("Verify stops a question that is still running and can ask it again", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/ask", async route => {
    if (++calls === 1) return; // never answered: the page aborts it
    await route.fulfill({ json: answer("slow", [[7]]) });
  });
  const { bar, box, turns } = await openVerify(page);
  await box.fill("slow");
  await box.press("Enter");
  await bar.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(turns.last()).toContainText("Stopped.");
  await expect(bar.getByRole("button", { name: "Ask" })).toBeVisible();
  await turns.last().getByRole("button", { name: "Retry" }).click();
  await expect(turns.last().getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await expect(turns).toHaveCount(1);
});

test("Verify offers Jump to latest after the reader scrolls up", async ({ page }) => {
  const rows = Array.from({ length: 60 }, (_, i) => [i]);
  await page.route("**/api/ask", route => route.fulfill({ json: answer(route.request().postDataJSON().question, rows) }));
  const { box, results } = await openVerify(page);
  for (const [i, question] of ["one", "two"].entries()) {
    await box.fill(question);
    await box.press("Enter");
    await expect(results).toHaveCount(i + 1);
  }
  const thread = page.getByRole("region", { name: "Conversation" });
  const jump = page.getByRole("button", { name: "Jump to latest" });
  await thread.evaluate(el => { el.scrollTop = 0; });
  await jump.click();
  await expect(jump).toHaveCount(0);
  expect(await thread.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight < 2)).toBe(true);
});

test("the assistant shows a failed run in the conversation and retries the same messages", async ({ page }) => {
  const sent: any[] = [];
  await page.route("**/api/assistant", async route => {
    sent.push(route.request().postDataJSON());
    if (sent.length === 1) return route.fulfill({ status: 502, json: { detail: "The model endpoint timed out." } });
    await route.fulfill({ headers: { "content-type": "text/event-stream" },
      body: frame("result", reply("Check these:\n\n1. The status `7011`\n2. See [datasets](#/datasets)\n\n```sql\nSELECT * FROM licenses\n```")) });
  });
  const { panel, box, log } = await openAssistant(page);
  await box.fill("What should I check?");
  await box.press("Shift+Enter");
  await expect(box).toHaveValue("What should I check?\n");
  await box.press("Enter");
  const failure = log.getByRole("alert");
  await expect(failure).toContainText("The model endpoint timed out.");
  await expect(page.locator(".toast")).toHaveCount(0);
  await failure.getByRole("button", { name: "Retry" }).click();

  // The reply renders its list, inline code, link and code block; SELECT * is not read as emphasis.
  await expect(log.getByRole("listitem")).toHaveCount(2);
  await expect(log.locator("code").first()).toHaveText("7011");
  await expect(log.getByRole("link", { name: "datasets" })).toHaveAttribute("href", "#/datasets");
  await expect(log.locator("pre")).toHaveText("SELECT * FROM licenses");
  await expect(failure).toHaveCount(0);
  expect(sent).toHaveLength(2);
  expect(sent[1]).toEqual(sent[0]);

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).include("#catalog-side-panel").analyze()).violations).toEqual([]);
    expect(await page.locator("body").evaluate(body => body.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 960 });
  await panel.getByRole("button", { name: "New conversation" }).click();
  await expect(log.locator(".chat-turn")).toHaveCount(0);
});
