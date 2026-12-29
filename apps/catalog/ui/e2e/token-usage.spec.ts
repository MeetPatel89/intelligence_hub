import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("distinguishes request capacity, turn totals, and historical byte diagnostics", async ({ page }) => {
  // The browser exercises both response versions without requiring a paid model.
  const errorMessages: string[] = [];
  page.on("pageerror", e => errorMessages.push(e.message));
  await page.route("**/api/usage?**", route => route.fulfill({ json: { groups: [
    { name: "assistant", calls: 2, execution_tokens: 8400, estimated_usage_calls: 0, unpriced_calls: 2,
      priced_micro_usd: null, estimated_cost_calls: 0 },
  ] } }));
  let turn = 0;
  await page.route("**/api/assistant", route => route.fulfill({ json: {
    reply: "Reviewed the definition.", context_sections: ["Current user"], tool_log: [], retrieval: { mode: "lexical" },
    context_budget: turn++ === 0 ? {
      version: 2, used: 3530, peak: 4000, limit: 32768, remaining_capacity: 29238, peak_utilization: 4000 / 32768,
      peak_reported_input: 3470, model_calls: 2, tool_calls: 1, execution_tokens: 8400, cost_micro_usd: null,
      stop_reason: "completed", calls: [{ id: 1, operation: "chat", model: "openai:fixture", method: "tokenizer",
        factor: 1.15, estimated_input: 3530, input_tokens: 3470, input_error: 60, output_tokens: 730,
        cached_input_tokens: 300, reasoning_tokens: 200, cache_write_tokens: 0, execution_tokens: 4200,
        usage_source: "reported", attempts: 1, cost_micro_usd: null }],
    } : { used: 1200, limit: 32768, provider_usage: { input_tokens: 900, output_tokens: 80 } },
  } }));
  await page.goto("/#/home");
  await expect(page.getByRole("heading", { name: "Model usage" })).toBeVisible();
  await expect(page.getByRole("row", { name: /assistant 2 8,400 Unpriced/ })).toBeVisible();
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  const send = async () => {
    await page.getByPlaceholder("Ask the modeling assistant…").fill("Explain this definition");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await page.getByRole("button", { name: /What I looked at/ }).last().click();
  };
  await send();
  await expect(page.getByText("Input capacity", { exact: true })).toBeVisible();
  await expect(page.getByText(/Turn total.*8,400 tokens/)).toBeVisible();
  await page.getByText("Model call 1 · 4,200 tokens").click();
  await expect(page.getByText(/Reported input 3,470/)).toBeVisible();
  await expect(page.getByText(/Estimate error \+60/)).toBeVisible();
  const diagnostics = page.locator(".assistant-diagnostics");
  await diagnostics.scrollIntoViewIfNeeded();
  await expect(diagnostics).toContainText("Unpriced");
  expect((await new AxeBuilder({ page }).include("#catalog-side-panel").analyze()).violations).toEqual([]);
  if (process.env.SHOTS) await page.locator("#catalog-side-panel").screenshot({ path: `${process.env.SHOTS}/assistant-usage.png` });
  await page.getByPlaceholder("Ask the modeling assistant…").fill("Explain the older turn");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("button", { name: /What I looked at/ })).toHaveCount(2);
  await page.getByRole("button", { name: /What I looked at/ }).last().click();
  await expect(page.getByText("Legacy byte estimate 1,200 / 32,768")).toBeVisible();
  expect(errorMessages).toEqual([]);
});
