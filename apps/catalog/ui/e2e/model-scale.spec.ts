import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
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

/** Every card lies inside the canvas: the diagram was fitted to what it shows. */
async function expectAllInView(canvas: Locator) {
  await expect.poll(async () => {
    const area = (await canvas.boundingBox())!;
    return canvas.locator(".react-flow__node").evaluateAll((nodes, a) => nodes.filter(n => {
      const r = n.getBoundingClientRect();
      return r.left < a.x - 1 || r.top < a.y - 1 || r.right > a.x + a.width + 1 || r.bottom > a.y + a.height + 1;
    }).length, area);
  }).toBe(0);
}

async function showAll(page: Page) {
  await page.getByRole("button", { name: "Show all", exact: true }).click();
}

test("opens a large domain focused on its most connected dataset, and draws all of it on request", async ({ page, request }) => {
  const model = await seedLargeModel(request);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const canvas = await open(page, model);
  // The fact with the most relationships, its 12 related datasets, and the relationships among them.
  const focus = page.getByRole("status").filter({ hasText: "Focused on" });
  await expect(focus).toContainText(`Focused on Scale fact 00 · 13 of ${model.datasets.length + 1}`);
  await expect(canvas.locator(".ds-node")).toHaveCount(13);
  await expectAllInView(canvas);
  await expect(page.getByRole("button", { name: "Auto-layout" })).toBeDisabled();

  await showAll(page);
  // The domain's datasets plus the one shared from another domain.
  await expect(canvas.locator(".ds-node")).toHaveCount(model.datasets.length + 1);
  await expectAllInView(canvas);
  await expect(canvas.locator(".react-flow__edge")).toHaveCount(model.relationships.length);
  // The default layout never stacks one card on another.
  const overlapping = await canvas.locator(".react-flow__node").evaluateAll(nodes => {
    const boxes = nodes.map(n => ({ id: n.getAttribute("data-id"), r: n.getBoundingClientRect() }));
    const pairs: string[] = [];
    for (const [i, a] of boxes.entries()) for (const b of boxes.slice(i + 1))
      if (a.r.left < b.r.right && b.r.left < a.r.right && a.r.top < b.r.bottom && b.r.top < a.r.bottom) pairs.push(`${a.id} / ${b.id}`);
    return pairs;
  });
  expect(overlapping).toEqual([]);
  // Showing everything is remembered for the domain.
  await page.reload();
  await expect(canvas.locator(".ds-node")).toHaveCount(model.datasets.length + 1);
  await expect(page.getByRole("button", { name: "Focus on selection" })).toBeDisabled();
  expect(errors).toEqual([]);
});

test("a selection brings its neighbours forward, and find goes to datasets and fields", async ({ page, request }) => {
  const model = await seedLargeModel(request, { domain: "focus" });
  const canvas = await open(page, model);
  const node = (name: string) => canvas.getByTestId(`rf__node-${name}`);
  const dim = `${model.domain}_dim_03`;
  await node(dim).locator(".ds-node-head").click();
  // The dimension and its fact stand out; the other cards and relationships step back until the pane is clicked.
  await expect(node(model.facts[0]).locator(".ds-node")).toHaveClass(/related/);
  await expect(node(`${model.domain}_dim_00`).locator(".ds-node")).toHaveClass(/dimmed/);
  await expect(canvas.locator(".react-flow__edge.related")).toHaveCount(1);
  await expect(canvas.locator(".react-flow__edge.dimmed")).toHaveCount(12);
  await canvas.locator(".react-flow__pane").click({ position: { x: 5, y: 5 } });
  await expect(canvas.locator(".ds-node.dimmed")).toHaveCount(0);

  // Focus on the selection shows only it and its neighbours: its fact and the dimension snowflaked from it.
  await node(dim).locator(".ds-node-head").click();
  await page.getByRole("button", { name: "Focus on selection" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Focused on" })).toContainText("Focused on Scale dimension 03 · 3 of");
  await expect(canvas.locator(".ds-node")).toHaveCount(3);

  // Find reaches a field of a dataset outside the focus: it focuses there, opens the card at the field and selects it.
  const find = page.getByRole("searchbox", { name: "Find in diagram" });
  await find.fill("attribute_07");
  await expect(page.getByRole("status").filter({ hasText: "found" })).toHaveText("1 found · Enter to go");
  await find.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Focused on" })).toContainText("Focused on Scale wide dataset");
  const row = node(model.wide).locator(".ds-node-field.found");
  await expect(row).toHaveText("Attribute 07");
  await expect(page.getByRole("complementary", { name: "Selected object" }).getByRole("heading", { name: /Scale wide dataset/ })).toBeVisible();
  await expect.poll(async () => {
    const [r, a] = [await row.boundingBox(), await canvas.boundingBox()];
    return !!r && !!a && r.y >= a.y && r.y + r.height <= a.y + a.height && r.x >= a.x && r.x + r.width <= a.x + a.width;
  }).toBe(true);
  await find.fill("no such thing");
  await expect(page.getByRole("status").filter({ hasText: "No match" })).toBeVisible();
});

test("relationships stay quiet until selected, then mark the fields they match", async ({ page, request }) => {
  const model = await seedLargeModel(request, { domain: "quiet" });
  const canvas = await open(page, model);
  const edge = (name: string) => canvas.getByTestId(`rf__edge-${name}`);
  await expect(edge(model.composite)).toHaveCount(1);
  // No edge shows its label until it is hovered or selected.
  await expect(canvas.locator(".react-flow__edge-textwrapper").first()).toBeHidden();
  await edge(model.composite).dispatchEvent("click");
  await expect(edge(model.composite)).toHaveClass(/selected-edge/);
  await expect(edge(model.composite).locator(".react-flow__edge-textwrapper")).toBeVisible();
  await expect(edge(model.composite)).toContainText("2 fields");
  // Both pairs of a composite relationship are marked, on both cards.
  await expect(canvas.locator(".ds-node-field.matched")).toHaveCount(4);
});

test("cards show their keys by default, and the detail chosen is kept", async ({ page, request }) => {
  const model = await seedLargeModel(request, { domain: "density" });
  const canvas = await open(page, model);
  await showAll(page);
  const card = (name: string) => canvas.getByTestId(`rf__node-${name}`).locator(".ds-node");
  const rows = (name: string) => card(name).locator(".ds-node-field");
  // The wide dataset shows its ID and the field its relationship matches, and folds the other 38.
  await expect(rows(model.wide)).toHaveCount(2);
  await expect(card(model.wide)).toContainText("+ 38 more fields");
  // A dataset with no key or related field shows its first five fields and says it has no ID.
  await expect(rows(model.keyless)).toHaveCount(5);
  await expect(card(model.keyless)).toContainText("no ID field set");
  await expect(card(model.keyless)).toContainText("+ 7 more fields");
  // Five metrics fold into one row; a dataset from another domain shows only its counts.
  await expect(card(model.facts[0])).toContainText("Σ 5 metrics");
  await expect(card(`${model.other}_owner`)).toHaveClass(/compact/);
  await expect(card(`${model.other}_owner`)).toContainText("2 fields");

  // One card opens on its own, and the cards below it move down rather than sit under it.
  await card(model.wide).getByRole("button", { name: "Show all fields of Scale wide dataset" }).dispatchEvent("click");
  await expect(rows(model.wide)).toHaveCount(40);
  const overlapping = await canvas.locator(".react-flow__node").evaluateAll(nodes => {
    const boxes = nodes.map(n => ({ id: n.getAttribute("data-id"), r: n.getBoundingClientRect() }));
    return boxes.flatMap((a, i) => boxes.slice(i + 1)
      .filter(b => a.r.left < b.r.right && b.r.left < a.r.right && a.r.top < b.r.bottom && b.r.top < a.r.bottom)
      .map(b => `${a.id} / ${b.id}`));
  });
  expect(overlapping).toEqual([]);

  // Compact removes every field row but keeps every relationship drawn, and the choice survives a reload.
  const detail = page.getByRole("group", { name: "Card detail" });
  await detail.getByRole("button", { name: "Compact" }).click();
  await expect(canvas.locator(".ds-node-field")).toHaveCount(40); // the card opened above stays open
  await card(model.wide).getByRole("button", { name: "Show fewer fields of Scale wide dataset" }).dispatchEvent("click");
  await expect(canvas.locator(".ds-node-field")).toHaveCount(0);
  await expect(canvas.locator(".react-flow__edge")).toHaveCount(model.relationships.length);
  await page.reload();
  await expect(detail.getByRole("button", { name: "Compact" })).toHaveAttribute("aria-pressed", "true");
  await expect(canvas.locator(".ds-node")).toHaveCount(model.datasets.length + 1);
  await expect(canvas.locator(".ds-node-field")).toHaveCount(0);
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

test("a dataset with 200 relationships can select the last one without fetching every definition", async ({ page, request }) => {
  const { cs, domain } = await smallModel(request, "many_joins");
  const orders = `${domain}_orders`;
  // Expand just the index to 500 datasets and 600 relationships. The open dataset is read from the server.
  await page.route(`**/api/model?cs=${cs}`, async route => {
    const model = await (await route.fetch()).json();
    const { dataset, relationship } = model.elements;
    const join = relationship[domain + "_placed_by"];
    for (let i = 1; i <= 498; i++) {
      const name = "customer_" + i;
      dataset[name] = { ...dataset[join.to], name, label: "Customer " + i };
      if (i < 200) relationship[name] = { ...join, name, to: name, label: "Placed by customer " + i };
      if (i <= 400) relationship["next_" + i] = { ...join, name: "next_" + i, from: name, to: "customer_" + (i + 1) };
    }
    await route.fulfill({ json: model });
  });
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const reads: string[] = [];
  page.on("request", req => {
    const path = new URL(req.url()).pathname;
    if (path.startsWith("/api/model/") || path.startsWith("/api/assistant")) reads.push(path);
  });
  await page.goto(`/#/datasets/${orders}?tab=Relationships`);
  const main = page.getByRole("main");
  await expect(main.getByRole("link", { name: "Relationships 200" })).toBeVisible();
  const last = main.getByRole("group", { name: "Placed by customer 199" });
  await last.getByRole("button", { name: /Ask assistant/ }).click();
  await expect(last).toContainText("Selected for assistant");
  await expect(page.getByRole("textbox", { name: "Message to assistant" })).toHaveAccessibleDescription(/Placed by customer 199/);
  await page.getByRole("separator", { name: "Resize side panel" }).press("End");
  await expect(main).toHaveCSS("width", "600px");
  expect(await main.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(reads).toEqual([`/api/model/dataset/${orders}`]);
});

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

test("a drop on a card's header opens the relationship form with the field still to choose", async ({ page, request }) => {
  const model = await smallModel(request, "header_drop");
  const canvas = await open(page, model);
  const handle = (label: string, side: string) =>
    canvas.locator(".ds-node").filter({ hasText: label }).locator(`.react-flow__handle.${side}[data-handleid="*"]`);
  const a = (await handle("Small orders", "source").boundingBox())!, b = (await handle("Small customers", "target").boundingBox())!;
  await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
  await page.mouse.down();
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 10 });
  await page.mouse.up();
  const form = page.getByRole("dialog", { name: "New relationship from Small orders" });
  await expect(form.getByLabel("Small orders field")).toHaveValue("");
});

test("auto-layout asks before replacing the shared layout and can be undone", async ({ page, request }) => {
  const model = await smallModel(request, "arrange");
  const canvas = await open(page, model);
  const layout = async () => (await (await request.get(`/api/layout/${model.domain}`)).json()).positions;
  const putLayout = () => page.waitForResponse(r => r.url().includes(`/api/layout/${model.domain}`) && r.request().method() === "PUT");
  const head = canvas.locator(".ds-node").filter({ hasText: "Small customers" }).locator(".ds-node-head");
  const box = (await head.boundingBox())!;
  let saved = putLayout();
  await page.mouse.move(box.x + 20, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + 60, box.y + 200, { steps: 8 });
  await page.mouse.up();
  await saved;
  const moved = await layout();
  // A move saves every card shown, not only the one moved.
  expect(Object.keys(moved).sort()).toEqual([`${model.domain}_customers`, `${model.domain}_orders`]);

  await page.getByRole("button", { name: "Auto-layout" }).click();
  const confirm = page.getByRole("dialog", { name: "Arrange the diagram automatically?" });
  await expect(confirm).toContainText("for everyone in this domain");
  await expect(confirm).toContainText("saved by j.doe");
  saved = putLayout();
  await confirm.getByRole("button", { name: "Arrange" }).click();
  await saved;
  expect(await layout()).not.toEqual(moved);
  saved = putLayout();
  await page.locator(".toasts").getByRole("button", { name: "Undo" }).click();
  await saved;
  expect(await layout()).toEqual(moved);
});

// Seeds a running catalog for manual review: SEED_URL=http://127.0.0.1:8000 npx playwright test -g "seed a large model"
test("lists and pickers draw a window of a large domain and search the rest", async ({ page, request }) => {
  const model = await seedLargeModel(request);
  const total = model.datasets.length;
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs: model.cs, domain: model.domain });
  await page.goto("/#/datasets");
  const main = page.getByRole("main");
  const sidebar = page.getByRole("navigation", { name: "Workspace navigation" });

  // The sidebar names the first datasets and links to the rest.
  await expect(sidebar.locator(".nav-datasets li")).toHaveCount(21);
  await expect(sidebar.getByRole("link", { name: `All ${total} datasets` })).toBeVisible();

  // The Datasets page draws one window, more on request, and filters over every dataset.
  await expect(main.locator(".list-row")).toHaveCount(50);
  await expect(main.getByRole("status").filter({ hasText: "Showing" })).toHaveText(`Showing 50 of ${total} datasets`);
  await main.getByRole("button", { name: "Show more" }).click();
  await expect(main.locator(".list-row")).toHaveCount(100);
  await main.getByRole("searchbox", { name: "Find a dataset" }).fill("wide");
  await expect(main.locator(".list-row")).toHaveCount(1);
  await main.getByRole("link", { name: "Scale wide dataset" }).click();
  // A dataset beyond the sidebar's first is listed there while it is open, and its fields were read on opening.
  await expect(sidebar.getByRole("link", { name: "Scale wide dataset" })).toHaveAttribute("aria-current", "page");
  await expect(sidebar.locator(".nav-datasets li")).toHaveCount(22);
  await expect(main.getByRole("heading", { level: 1, name: "Scale wide dataset" })).toBeVisible();

  // Object lists are windowed the same way, and keep the selected row in view.
  await page.goto("/#/relationships");
  const rows = main.locator(".object-list tbody tr");
  await expect(rows).toHaveCount(50);
  await main.getByRole("searchbox", { name: "Find among relationships" }).fill(model.labels[model.wide] ?? "wide");
  await expect.poll(() => rows.count()).toBeLessThan(50);

  // A dataset is chosen from the first matches of a search, never from a list of every dataset.
  await main.getByRole("button", { name: "+ Relationship" }).click();
  const dialog = page.getByRole("dialog");
  const from = dialog.getByRole("combobox", { name: "From dataset" });
  const find = dialog.getByRole("searchbox", { name: "Find from dataset" });
  await expect(find).toBeVisible();
  await expect(dialog.getByRole("status")).toHaveText("Showing the first 30 matches. Type to narrow the list.");
  expect(await from.locator("option").count()).toBe(31);
  await find.fill("wide");
  await expect(from.locator("option")).toHaveCount(2);
  await from.selectOption(model.wide);
  // The related dataset lists this domain's datasets first, and the fields are the whole dataset's.
  const related = dialog.getByRole("combobox", { name: "Related dataset" });
  await expect(related).toBeVisible();
  await dialog.getByRole("searchbox", { name: "Find related dataset" }).fill("Scale fact 00");
  await related.selectOption(model.facts[0]);
  await expect(dialog.getByRole("combobox", { name: "Scale wide dataset field" }).locator("option", { hasText: "Attribute 07" })).toBeAttached();

  // The header search asks the server.
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  const search = page.getByRole("searchbox", { name: "Search datasets, fields, values" });
  await search.fill("attribute_07");
  await expect(page.locator(".search-results li")).toHaveCount(1);
  await expect(page.locator(".search-results li")).toContainText("Scale wide dataset › Attribute 07");
});

test("seed a large model for manual review", async ({ playwright }) => {
  test.skip(!process.env.SEED_URL, "Set SEED_URL to seed a running catalog.");
  const request = await playwright.request.newContext({ baseURL: process.env.SEED_URL });
  const model = await seedLargeModel(request, { domain: process.env.SEED_DOMAIN || "scale" });
  console.log(`Seeded ${model.datasets.length} datasets in change set ${model.cs}; open #/model with domain ${model.domain}.`);
});
