import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { seedLargeModel, type LargeModel } from "./largeModel";

const developer = { "X-User": "j.doe", "X-Role": "developer" };

async function open(page: Page, model: { cs: string; domain: string }) {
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

/** Two related datasets, small enough that every card is on screen. */
async function smallModel(request: APIRequestContext, domain: string) {
  const post = async (path: string, data: any) => {
    const response = await request.post(path, { headers: developer, data });
    expect(response.ok(), await response.text()).toBeTruthy();
    return response.json();
  };
  const { id: cs } = await post("/api/changesets", { title: domain });
  const edit = (kind: string, after: any) => post("/api/edit", { kind, cs_id: cs, element_id: after.name, after });
  const field = (name: string, label: string) => ({ name, label, expression: { sql: "PRODUCER_USERID_C" } });
  await edit("domain", { name: domain, label: domain });
  await edit("dataset", { name: `${domain}_orders`, label: "Small orders", domain, connection: "local", source: "PRODUCER_LICENSES",
    primary_key: ["order_id"], fields: [field("order_id", "Order ID"), field("customer_id", "Customer")] });
  await edit("dataset", { name: `${domain}_customers`, label: "Small customers", domain, connection: "local", source: "PRODUCER_KEY",
    primary_key: ["customer_id"], fields: [field("customer_id", "Customer ID")] });
  await edit("relationship", { name: `${domain}_placed_by`, label: "Placed by", domain, from: `${domain}_orders`, to: `${domain}_customers`,
    from_columns: ["customer_id"], to_columns: ["customer_id"], cardinality: "many_to_one", join_type: "left_outer" });
  return { cs, domain };
}

test("a card follows the pointer while dragged and the viewport survives a save", async ({ page, request }) => {
  const model = await smallModel(request, "canvas_state");
  const canvas = await open(page, model);
  const head = canvas.locator(".ds-node").filter({ hasText: "Small customers" }).locator(".ds-node-head");
  const before = (await head.boundingBox())!;
  await page.mouse.move(before.x + 20, before.y + before.height / 2);
  await page.mouse.down();
  await page.mouse.move(before.x + 120, before.y + 90, { steps: 8 });
  // Mid-drag, before the button is released, the card is already under the pointer.
  const during = (await head.boundingBox())!;
  expect(during.x - before.x).toBeGreaterThan(60);
  await page.mouse.up();

  // Zoom away from the initial fit, then save an edit: the canvas keeps the viewport and is not rebuilt.
  await canvas.getByRole("button", { name: "Zoom in" }).click();
  await canvas.getByRole("button", { name: "Zoom in" }).click();
  const viewport = canvas.locator(".react-flow__viewport");
  await expect.poll(async () => viewport.getAttribute("style")).toContain("scale(");
  await page.waitForTimeout(400);
  const transform = await viewport.getAttribute("style");
  await canvas.locator(".react-flow").evaluate(element => element.setAttribute("data-probe", "kept"));
  await canvas.getByTestId(`rf__edge-${model.domain}_placed_by`).dispatchEvent("click");
  const panel = page.getByRole("complementary", { name: "Selected object" });
  await panel.getByRole("button", { name: "Edit relationship" }).click();
  const dialog = page.getByRole("dialog", { name: "Relationship: Placed by" });
  await dialog.getByRole("textbox", { name: "Name" }).fill("Placed by customer");
  await dialog.getByRole("button", { name: "Save to change set" }).click();
  await expect(dialog).toBeHidden();
  await expect(panel.getByRole("heading", { name: /Placed by customer/ })).toBeVisible();
  await expect(canvas.locator(".react-flow")).toHaveAttribute("data-probe", "kept");
  expect(await viewport.getAttribute("style")).toBe(transform);
});

// Seeds a running catalog for manual review: SEED_URL=http://127.0.0.1:8000 npx playwright test -g "seed a large model"
test("seed a large model for manual review", async ({ playwright }) => {
  test.skip(!process.env.SEED_URL, "Set SEED_URL to seed a running catalog.");
  const request = await playwright.request.newContext({ baseURL: process.env.SEED_URL });
  const model = await seedLargeModel(request, { domain: process.env.SEED_DOMAIN || "scale" });
  console.log(`Seeded ${model.datasets.length} datasets in change set ${model.cs}; open #/model with domain ${model.domain}.`);
});
