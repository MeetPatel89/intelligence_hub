import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const step = (id: number, state: string, label: string, extra: object = {}) =>
  frame("progress", { type: "step", id, state, label, depth: 0, ...extra });

const RESULT = {
  reply: "Licenses holds one row per producer license line.", proposals: [], questions: [], tool_log: [],
  context_sections: ["Current user"], retrieval: { mode: "lexical" }, context_budget: null,
};

test("shows what the assistant did while it thought, then keeps it collapsed above the reply", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/api/assistant", route => route.fulfill({
    headers: { "content-type": "text/event-stream" },
    body: [
      ": waiting\n\n",
      step(1, "start", "Gathering context"),
      step(5, "start", "Search", { depth: 1 }), step(6, "start", "Read metadata", { depth: 2 }),
      step(6, "done", "Read metadata", { duration_ms: 2 }), step(5, "done", "Search", { duration_ms: 4 }),
      step(7, "start", "Review context", { depth: 1 }), step(7, "done", "Review context", { duration_ms: 2 }),
      step(1, "done", "Gathering context", { duration_ms: 12 }),
      step(2, "start", "Thinking"), step(2, "done", "Thinking", { duration_ms: 1400 }),
      frame("progress", { type: "thought", source: "note", text: "I will read the dataset first." }),
      step(3, "start", "Searching the catalog", { detail: "license status" }),
      step(3, "done", "Searching the catalog", { duration_ms: 40 }),
      step(4, "start", "Reading a table's structure", { detail: "NOPE" }),
      step(4, "error", "Reading a table's structure", { duration_ms: 5, error: "Unknown source table." }),
      frame("result", RESULT),
    ].join(""),
  }));
  await page.goto("/#/home");
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  await page.getByPlaceholder("Ask the modeling assistant…").fill("What does one license row mean?");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const log = page.getByRole("log", { name: "Assistant conversation" });
  await expect(log.getByText(RESULT.reply)).toBeVisible();
  const summary = log.getByRole("button", { name: /Thought for .* 2 main steps/ });
  await expect(summary).toHaveAttribute("aria-expanded", "false");
  await expect(log.getByText("I will read the dataset first.")).toBeHidden();
  await summary.click();
  await expect(log.getByText("I will read the dataset first.")).toBeVisible();
  await expect(log.getByText("Searching the catalog", { exact: true })).toHaveCount(2);
  await expect(log.locator(".activity-step .step-icon.retrieval")).toHaveCount(2);
  await expect(log.locator(".activity-step .step-icon.model")).toHaveCount(1);
  await expect(log.locator(".activity-step.error .step-icon")).toBeVisible();
  const nested = log.locator(".activity-step").filter({ hasText: "Read metadata" });
  await expect(nested).toContainText("Nested under Searching the catalog");
  await expect(nested.locator(".step-line")).toHaveCount(2);
  await expect(nested.locator(".step-line.continued")).toBeVisible();
  await expect(log.getByText("license status")).toBeVisible();
  await expect(log.getByText("Unknown source table.")).toBeVisible();
  await expect(log.getByRole("button", { name: /What I looked at/ })).toContainText("1 context section · 0 tool calls");
  if (process.env.SHOTS) await log.screenshot({ path: `${process.env.SHOTS}/assistant-activity.png` });
  expect((await new AxeBuilder({ page }).include("#catalog-side-panel").analyze()).violations).toEqual([]);
  expect(errors).toEqual([]);
});

test("folds long step text and notes, and opens them on request", async ({ page }) => {
  const long = ("Join producer licenses to producer key and producer LOA, then match RegEd LOA codes using business code, "
    + "license jurisdiction and producer type derived from the producer indicator. ").repeat(3).trim();
  const note = Array.from({ length: 9 }, (_, i) =>
    `Point ${i + 1}: the join between licenses and the lookup table takes its key from two tables.`).join("\n");
  await page.route("**/api/assistant", route => route.fulfill({
    headers: { "content-type": "text/event-stream" },
    body: [
      step(1, "start", "Thinking"), step(1, "done", "Thinking", { duration_ms: 900 }),
      frame("progress", { type: "thought", source: "note", text: note }),
      step(2, "start", "Reading the SQL", { detail: long }), step(2, "done", "Reading the SQL", { duration_ms: 9 }),
      step(3, "start", "Searching the catalog", { detail: "license status" }),
      step(3, "error", "Searching the catalog", { duration_ms: 40, error: long }),
      frame("result", RESULT),
    ].join(""),
  }));
  await page.goto("/#/home");
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  await page.getByPlaceholder("Ask the modeling assistant…").fill("Add this relationship");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const log = page.getByRole("log", { name: "Assistant conversation" });
  await log.getByRole("button", { name: /Thought for/ }).click();
  const cut = (fold: ReturnType<typeof log.locator>) => fold.evaluate(el => el.scrollHeight > el.clientHeight + 1);

  // A long detail shows its first lines; the whole text is there to open, and folds again.
  const reading = log.locator(".activity-step").filter({ hasText: "Reading the SQL" });
  const detail = reading.locator(".activity-fold");
  await expect(detail).toHaveText(long);
  const more = reading.getByRole("button", { name: "Show more of Reading the SQL" });
  await expect(more).toHaveAttribute("aria-expanded", "false");
  expect(await cut(detail)).toBe(true);
  if (process.env.SHOTS) await log.screenshot({ path: `${process.env.SHOTS}/activity-folded.png` });
  await more.focus();
  await page.keyboard.press("Enter");
  const less = reading.getByRole("button", { name: "Show less of Reading the SQL" });
  await expect(less).toHaveAttribute("aria-expanded", "true");
  expect(await cut(detail)).toBe(false);
  await less.click();
  await expect(more).toHaveAttribute("aria-expanded", "false");
  expect(await cut(detail)).toBe(true);

  // A short detail has no control; a long error and a long note fold the same way.
  const searching = log.locator(".activity-step").filter({ hasText: "Searching the catalog" });
  await expect(searching.locator(".activity-detail").getByRole("button")).toHaveCount(0);
  await searching.getByRole("button", { name: "Show more of the error of Searching the catalog" }).click();
  expect(await cut(searching.locator(".activity-error .activity-fold"))).toBe(false);
  const thought = log.locator(".activity-thought .activity-fold");
  expect(await cut(thought)).toBe(true);
  await log.getByRole("button", { name: "Show more of this note" }).click();
  expect(await cut(thought)).toBe(false);
  await expect(log.getByRole("button", { name: "Show less of this note" })).toBeVisible();
  if (process.env.SHOTS) await log.screenshot({ path: `${process.env.SHOTS}/activity-unfolded.png` });
  expect((await new AxeBuilder({ page }).include("#catalog-side-panel").analyze()).violations).toEqual([]);
});

test("stops a turn that is still thinking", async ({ page }) => {
  let release = () => {};
  await page.route("**/api/assistant", route => new Promise<void>(resolve => { release = resolve; })
    .then(() => route.abort().catch(() => {})));
  await page.goto("/#/home");
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  await page.getByPlaceholder("Ask the modeling assistant…").fill("Model this dataset with me");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const log = page.getByRole("log", { name: "Assistant conversation" });
  await expect(log).toHaveAttribute("aria-busy", "true");
  await expect(log.getByRole("status")).toHaveText("Thinking");
  await page.getByPlaceholder("Ask the modeling assistant…").fill("And then the next one");
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(log.getByText(/^Stopped\. Any proposals/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeVisible();
  await expect(log).toHaveAttribute("aria-busy", "false");
  await expect(page.getByPlaceholder("Ask the modeling assistant…")).toHaveValue("And then the next one");
  release();
});
