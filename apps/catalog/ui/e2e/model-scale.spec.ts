import { expect, test, type Page } from "@playwright/test";
import { seedLargeModel, type LargeModel } from "./largeModel";

async function open(page: Page, model: LargeModel & { cs: string }) {
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs: model.cs, domain: model.domain });
  await page.goto("/#/model");
  return page.getByRole("region", { name: "Dataset relationships diagram" });
}

test("draws every dataset and relationship of a large domain", async ({ page, request }) => {
  const model = await seedLargeModel(request);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const canvas = await open(page, model);
  // The domain's datasets plus the one shared from another domain.
  await expect(canvas.locator(".ds-node")).toHaveCount(model.datasets.length + 1);
  await expect(canvas.locator(".react-flow__edge")).toHaveCount(model.relationships.length);
  expect(errors).toEqual([]);
});

// Seeds a running catalog for manual review: SEED_URL=http://127.0.0.1:8000 npx playwright test -g "seed a large model"
test("seed a large model for manual review", async ({ playwright }) => {
  test.skip(!process.env.SEED_URL, "Set SEED_URL to seed a running catalog.");
  const request = await playwright.request.newContext({ baseURL: process.env.SEED_URL });
  const model = await seedLargeModel(request, { domain: process.env.SEED_DOMAIN || "scale" });
  console.log(`Seeded ${model.datasets.length} datasets in change set ${model.cs}; open #/model with domain ${model.domain}.`);
});
