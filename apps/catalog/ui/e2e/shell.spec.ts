import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";

const inputs: { question: string; dialect: string; sql: string }[] = JSON.parse(
  readFileSync(new URL("../../../../samples/producer_licensing/studio_queries.json", import.meta.url), "utf8"),
);
const developer = { "X-User": "j.doe", "X-Role": "developer" };
const reviewer = { "X-User": "r.kim", "X-Role": "reviewer" };
const title = "Shell review fixtures";

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function prepareWorkspace(request: APIRequestContext) {
  const status = await json(await request.get("/api/status"));
  const session = await json(await request.post("/api/studio/sessions", {
    headers: developer,
    data: { title, request_key: randomUUID(), domain: "general", domain_label: "General",
      queries: inputs.map(input => ({ ...input, connection: status.connection })) },
  }));
  const path = `/api/studio/sessions/${session.id}`;
  const details = async () => json(await request.get(path, { headers: developer }));
  await json(await request.post(path + "/analyze", { headers: developer, data: { revision: session.revision } }));
  await expect.poll(async () => {
    const current = await details();
    return { analyzed: current.analyzed, running: current.state === "analyzing" };
  }).toEqual({ analyzed: inputs.length, running: false });

  let workspace = await details();
  for (const decision of workspace.decisions) {
    await json(await request.post(path + "/decisions/" + decision.id, {
      headers: reviewer, data: { revision: workspace.revision, choice: Object.keys(decision.options)[0] },
    }));
    workspace = await details();
  }
  await json(await request.post(path + "/validate", { headers: reviewer, data: { revision: workspace.revision } }));
  await expect.poll(async () => Boolean((await details()).report)).toBe(true);
  return details();
}

test.describe("catalog shell routes", () => {
  let workspace: Awaited<ReturnType<typeof prepareWorkspace>>;

  test.beforeAll(async ({ request }) => {
    workspace = await prepareWorkspace(request);
  });

  test("the icon sidebar remembers the desktop layout and keeps the mobile drawer independent", async ({ page }) => {
    await page.addInitScript(cs => {
      localStorage.setItem("local.csId", cs);
      localStorage.setItem("local.domain", "general");
    }, workspace.cs_id);
    await page.route("**/api/corrections?*", route => route.fulfill({ json: { total: 12, items: [] } }));
    await page.goto("/#/datasets/producer_licenses?tab=Relationships");
    const sidebar = page.getByRole("complementary", { name: "Catalog navigation" });
    const nav = sidebar.getByRole("navigation");
    const main = page.getByRole("main");
    const datasets = nav.getByRole("link", { name: "Datasets", exact: true });
    const shortcut = nav.getByRole("link", { name: /Producer Licenses/ });
    const collapse = sidebar.getByRole("button", { name: "Collapse sidebar" });
    const expand = sidebar.getByRole("button", { name: "Expand sidebar" });
    const tooltip = page.getByRole("tooltip");
    await expect(sidebar).toHaveCSS("width", "216px");
    await expect(shortcut).toHaveAttribute("aria-current", "page");
    await expect(collapse).toHaveAttribute("aria-expanded", "true");
    const width = (await main.boundingBox())!.width;
    await collapse.press("Enter");
    await expect(sidebar).toHaveCSS("width", "56px");
    await expect(main).toHaveCSS("width", width + 160 + "px");
    await expect(expand).toBeFocused();
    await expect(expand).toHaveAttribute("aria-expanded", "false");
    await expect(shortcut).toHaveCount(0);
    await expect(datasets).toHaveAttribute("aria-current", "page");
    await expect(main.getByRole("link", { name: /^Relationships/ })).toHaveAttribute("aria-current", "page");
    await page.keyboard.press("Tab");
    await expect(tooltip).toHaveText("Home");
    await page.keyboard.press("Escape");
    await expect(tooltip).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Home" })).toBeFocused();
    await datasets.hover();
    await expect(tooltip).toHaveText("Datasets");
    await expect(tooltip).toBeInViewport();
    expect((await tooltip.locator("span").boundingBox())!.x).toBeGreaterThan(56);
    await tooltip.hover();
    await expect(tooltip).toBeVisible();
    const issues = nav.getByRole("link", { name: "Issues (12 open)" });
    await issues.hover();
    await expect(tooltip).toHaveText("Issues (12 open)");
    await expect(issues.locator(".issue-dot")).toBeVisible();
    await sidebar.locator("footer button").focus();
    await expect(tooltip).toHaveText("Model off (rules)");
    expect((await new AxeBuilder({ page }).include("#catalog-navigation").analyze()).violations).toEqual([]);
    await datasets.click();
    await expect(page).toHaveURL(/#\/datasets$/);
    await expect(tooltip).toHaveCount(0);
    await page.reload();
    await expect(sidebar).toHaveCSS("width", "56px");
    await expect(main.getByRole("link", { name: "Producer Licenses", exact: true })).toBeVisible();
    for (const name of ["Model view", "Knowledge Studio", "Change sets"]) {
      await nav.getByRole("link", { name, exact: true }).click();
      await expect(main.getByRole("heading", { level: 1, name, exact: true })).toBeVisible();
      await expect(sidebar).toHaveCSS("width", "56px");
    }

    await page.setViewportSize({ width: 900, height: 710 });
    const menu = page.getByRole("button", { name: "Menu", exact: true });
    await expect(nav).toBeHidden();
    await menu.click();
    await expect(shortcut).toBeVisible();
    await expect(sidebar.getByRole("button", { name: "Close menu" })).toBeFocused();
    await expect(expand).toHaveCount(0);
    await page.setViewportSize({ width: 901, height: 500 });
    await expect(sidebar).toHaveCSS("width", "56px");
    const runs = nav.getByRole("link", { name: "Agent runs" });
    await runs.focus();
    await expect(tooltip).toHaveText("Agent runs");
    await expect(tooltip).toBeInViewport();
    await expect(expand).toBeInViewport();
    await runs.press("Enter");
    await expect(runs).toHaveAttribute("aria-current", "page");
    await expand.click();
    await expect(sidebar).toHaveCSS("width", "216px");
    await expect(runs).toBeInViewport({ ratio: 1 });
    await collapse.click();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(nav).toBeHidden();
    await menu.click();
    await shortcut.click();
    await expect(nav).toBeHidden();
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(sidebar).toHaveCSS("width", "56px");
    await expand.press("Space");
    await expect(sidebar).toHaveCSS("width", "216px");
    await expect(shortcut).toHaveAttribute("aria-current", "page");
    await page.reload();
    await expect(collapse).toBeVisible();
  });

  test("Studio breadcrumbs follow the landing cards, review, object selection and dataset tabs", async ({ page, request }) => {
    const cs = workspace.cs_id;
    await page.addInitScript(id => {
      localStorage.setItem("local.csId", id);
      localStorage.setItem("local.domain", "general");
    }, cs);
    const model = await json(await request.get("/api/model", { headers: developer, params: { cs } }));
    const dataset = model.elements.dataset.producer_licenses;
    // The second page is only available under All.
    await page.route("**/api/studio?*", async route => {
      const overview = await json(await route.fetch());
      const sessions = Array.from({ length: 31 }, (_, i) => ({ ...workspace, title: "Session " + i, state: "published" }));
      await route.fulfill({ json: { ...overview, pending: { dataset: 1 }, sessions } });
    });
    const main = page.getByRole("main");
    const trail = main.getByRole("navigation", { name: "Breadcrumb" });
    const home = trail.getByRole("link", { name: "Knowledge Studio" });
    await page.goto("/#/studio");
    await main.getByRole("button", { name: "All", exact: true }).click();
    await main.getByRole("button", { name: "Next" }).click();
    await expect(main.getByRole("link", { name: "Session 30" })).toBeVisible();
    const origin = page.url();
    for (const [name, label] of [
      [/Business concepts/, "Domain & concepts"], [/Metrics/, "Metrics"], [/Queries/, "Verified queries"],
      [/Query library and catalog/, "Query library and catalog"], [/Source metadata/, "Technical catalog"],
      [/Dataset relationships/, "Model view"], [/Put a question to the catalog/, "Ask"], [/Publication history/, "Change sets"],
      [/Review change set/, cs], [/Compare variants/, "Compare variants"],
    ] as const) {
      await main.getByRole("link", { name }).first().click();
      await expect(trail.locator("[aria-current=page]")).toHaveText(label);
      await home.click();
      await expect(page).toHaveURL(origin);
      await expect(main.getByRole("link", { name: "Session 30" })).toBeVisible();
    }
    await main.getByRole("link", { name: /Datasets/ }).click();
    await expect(trail.locator("[aria-current=page]")).toHaveText("Datasets");
    await main.getByRole("link", { name: dataset.label, exact: true }).click();
    await main.getByRole("link", { name: /^Relationships/ }).click();
    const detail = page.url();
    await page.reload();
    await expect(trail.getByRole("link")).toHaveText(["Knowledge Studio", "Datasets"]);
    await expect(trail.locator("[aria-current=page]")).toHaveText(dataset.label);
    await expect(main.getByRole("link", { name: /^Relationships/ })).toHaveAttribute("aria-current", "page");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await trail.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    await trail.getByRole("link", { name: "Datasets" }).press("Enter");
    await expect(trail.locator("[aria-current=page]")).toHaveText("Datasets");
    await page.goBack();
    await expect(page).toHaveURL(detail);
    await page.goForward();
    await home.click();
    await expect(page).toHaveURL(origin);
    await expect(main.getByRole("button", { name: "All", exact: true })).toHaveAttribute("aria-pressed", "true");
    await main.getByRole("link", { name: /Datasets/ }).click();
    await page.getByRole("button", { name: "Menu", exact: true }).click();
    await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Datasets", exact: true }).click();
    await expect(page).toHaveURL(/#\/datasets$/);
    await expect(trail).toHaveCount(0);
  });

  // Every route in both themes: the dark one replaces each colour, so each text pair is measured again.
  for (const [theme, width] of [["light", 1440], ["light", 390], ["dark", 1440], ["dark", 390]] as const) {
    test(`keeps catalog and Studio routes readable at ${width}px${theme === "dark" ? " in the dark theme" : ""}`, async ({ page, request }, testInfo) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: width === 390 ? 844 : 960 });
      await page.addInitScript(({ cs, input, theme }) => {
        localStorage.setItem("local.csId", cs);
        // The domain of this change set: a page opens on the first domain otherwise, and other files publish one.
        localStorage.setItem("local.domain", "general");
        localStorage.setItem("local.workbench", JSON.stringify(input));
        if (theme === "dark") localStorage.setItem("theme", "dark");
      }, { cs: workspace.cs_id, input: inputs[0], theme });
      const model = await json(await request.get("/api/model", { headers: developer, params: { cs: workspace.cs_id } }));
      const dataset = model.elements.dataset.producer_licenses;
      const datasetRoute = `datasets/${dataset.name}`;
      const session = `studio/${workspace.id}`;
      const queryId = workspace.report.queries[0].query;
      const queryRef = encodeURIComponent(`verified_query:${queryId}`);
      const metric = Object.keys(model.elements.metric || {})[0];
      const object = `studio/object/${encodeURIComponent(`dataset:${dataset.name}`)}?cs=${workspace.cs_id}`;
      const routes = [
        { name: "home", path: "home", heading: /^My work/, ready: "Model usage" },
        { name: "studio", path: "studio", heading: "Knowledge Studio", ready: "Modeling sessions" },
        { name: "domain", path: "domain", heading: model.elements.domain.general.label },
        { name: "model", path: "model", heading: "Model view" },
        { name: "datasets", path: "datasets", heading: "Datasets" },
        { name: "dataset", path: datasetRoute, heading: dataset.label },
        ...["Fields", "Relationships", "Values", "Checks", "Code"].map(tab => ({
          name: `dataset-${tab.toLowerCase()}`, path: `${datasetRoute}?tab=${tab}`, heading: dataset.label,
        })),
        { name: "relationships", path: "relationships", heading: "Relationships" },
        { name: "metrics", path: "metrics", heading: "Metrics" },
        ...(metric ? [{ name: "metric", path: `metrics/${metric}`, heading: "Metrics" }] : []),
        { name: "values", path: "values", heading: "Value mappings" },
        { name: "queries", path: "queries", heading: "Verified queries" },
        { name: "runs", path: "runs", heading: "Agent runs" },
        { name: "ask", path: "ask", heading: "New chat" },
        { name: "changesets", path: "changesets", heading: "Change sets" },
        { name: "change-set-review", path: `changesets/${workspace.cs_id}`, heading: workspace.cs_id },
        { name: "issues", path: "issues", heading: "Issues and corrections" },
        { name: "technical", path: "technical", heading: "Technical catalog" },
        { name: "assets", path: "assets", heading: "Agent assets" },
        { name: "import", path: "studio/import?resume=1", heading: "Add queries" },
        { name: "compare", path: "studio/compare", heading: "Compare variants" },
        { name: "evidence", path: "studio/evidence", heading: "SQL evidence" },
        { name: "create", path: "studio/create", heading: "Create object" },
        { name: "create-definition", path: `studio/create/concept?name=Test+concept&cs=${workspace.cs_id}`, heading: "Test concept" },
        { name: "source", path: "studio/source", heading: "Technical catalog" },
        { name: "library", path: "studio/library", heading: "Query library and catalog" },
        { name: "library-query", path: `studio/library/${queryRef}`, heading: "Query library and catalog" },
        { name: "object-editor", path: object, heading: dataset.label },
        { name: "inbox", path: "studio/inbox", heading: "Decision inbox" },
        { name: "session-queries", path: session, heading: title, ready: "Queries" },
        { name: "session-query-details", path: `${session}/queries/${workspace.queries[0].artifact}`, heading: title, ready: inputs[0].question },
        { name: "session-import", path: `${session}/import`, heading: "Add queries" },
        { name: "session-findings", path: `${session}/findings`, heading: title, ready: "Findings" },
        { name: "session-review", path: `${session}/review`, heading: title, ready: "Review decisions" },
        { name: "session-validation", path: `${session}/validate/${queryId}`, heading: title, ready: "Reference comparison" },
        { name: "session-publish", path: `${session}/publish`, heading: title, ready: "Publish knowledge model" },
      ];
      const errors: string[] = [];
      page.on("pageerror", error => errors.push(error.message));
      const main = page.getByRole("main");

      for (const { name, path, heading, ready } of routes) {
        await test.step(name, async () => {
          await page.goto(`/#/${path}`);
          expect(await page.evaluate(() => document.documentElement.dataset.theme ?? "light")).toBe(theme);
          await expect(main.getByRole("heading", { level: 1, name: heading, exact: true })).toBeVisible();
          if (ready) await expect(main.getByRole("heading", { name: ready, exact: true })).toBeVisible();
          await expect(main.getByText("Loading…", { exact: true })).toHaveCount(0);
          await main.evaluate(element => element.scrollTo(0, 0));
          const overflow = await page.evaluate(() =>
            [document.documentElement, document.querySelector("main")!, document.querySelector(".page")!]
              .filter(el => el.scrollWidth > el.clientWidth + 1)
              .map(el => ({ element: el.className || el.tagName, scroll: el.scrollWidth, width: el.clientWidth })),
          );
          expect(overflow).toEqual([]);
          const axe = await new AxeBuilder({ page }).withRules(["color-contrast"]).analyze();
          expect(axe.violations).toEqual([]);
          expect(errors).toEqual([]);
          await page.screenshot({ path: testInfo.outputPath(`${name}.png`), animations: "disabled" });
        });
      }
    });
  }
});

test("someone switches to the dark theme, and their browser shows it from the first paint next time", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const background = () => page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
  const luminance = (color: string) => {
    const [red, green, blue] = color.match(/\d+/g)!.map(Number);
    return (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255;
  };
  await page.goto("/#/home");
  const html = page.locator("html");
  // Nobody is given the dark theme: it is chosen.
  await expect(html).not.toHaveAttribute("data-theme", "dark");
  expect(luminance(await background())).toBeGreaterThan(0.9);
  await page.getByRole("button", { name: "Use the dark theme", exact: true }).click();
  await expect(html).toHaveAttribute("data-theme", "dark");
  expect(luminance(await background())).toBeLessThan(0.15);
  expect(await page.evaluate(() => localStorage.getItem("theme"))).toBe("dark");
  const light = page.getByRole("button", { name: "Use the light theme", exact: true });
  await expect(light).toBeVisible();
  await expect(page.getByRole("button", { name: "Use the dark theme", exact: true })).toHaveCount(0);

  // A reload is dark from the first paint: the page says so by itself, before the app's script has loaded.
  await page.route("**/assets/*.js", route => route.abort());
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(html).toHaveAttribute("data-theme", "dark");
  await expect(page.locator("#root")).toBeEmpty();
  expect(luminance(await background())).toBeLessThan(0.15);
  await page.unroute("**/assets/*.js");
  await page.reload();
  await expect(light).toBeVisible();
  await expect(html).toHaveAttribute("data-theme", "dark");

  // Back to the light theme, which is kept by keeping nothing.
  await light.click();
  await expect(html).not.toHaveAttribute("data-theme", "dark");
  expect(await page.evaluate(() => localStorage.getItem("theme"))).toBeNull();
  await page.reload();
  await expect(page.getByRole("button", { name: "Use the dark theme", exact: true })).toBeVisible();
  expect(luminance(await background())).toBeGreaterThan(0.9);
  expect(errors).toEqual([]);
});

test("opens the selected domain's datasets without loading source tables", async ({ page, request }) => {
  const { id: cs } = await json(await request.post("/api/changesets", {
    headers: developer, data: { title: "Dataset navigation" },
  }));
  const empty = "navigation_empty";
  const populated = "navigation_populated";
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", {
      headers: developer, data: { kind, cs_id: cs, element_id: after.name, after },
    }));
  await edit("domain", { name: empty, label: "Empty domain" });
  await edit("domain", { name: populated, label: "Populated domain" });
  await edit("dataset", {
    name: "navigation_licenses", label: "License rows", domain: populated, row_meaning: "One source license row",
    connection: "local", source: "PRODUCER_LICENSES",
    fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } }],
  });

  await page.addInitScript(({ cs, empty }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", empty);
  }, { cs, empty });
  const sourceRequests: string[] = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/technical/tables") sourceRequests.push(request.url());
  });
  await page.goto("/#/home");
  const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
  const datasets = navigation.getByRole("link", { name: "Datasets", exact: true });
  const main = page.getByRole("main");
  await datasets.click();
  await expect(page).toHaveURL(/#\/datasets$/);
  await expect(datasets).toHaveAttribute("aria-current", "page");
  await expect(main.getByRole("heading", { name: "Datasets", exact: true })).toBeVisible();
  await expect(main.getByText("No datasets in this domain.")).toBeVisible();
  await expect(main.getByRole("link", { name: "Technical catalog" })).toHaveAttribute("href", "#/technical");
  expect(sourceRequests).toEqual([]);

  await page.getByRole("combobox", { name: "Domain", exact: true }).selectOption(populated);
  await expect(page).toHaveURL(/#\/home$/);
  await datasets.click();
  await expect(page).toHaveURL(/#\/datasets$/);
  await expect(main.getByText("One source license row")).toBeVisible();
  await main.getByRole("link", { name: "License rows", exact: true }).click();
  await expect(page).toHaveURL(/#\/datasets\/navigation_licenses$/);
  await expect(main.getByRole("heading", { name: "License rows", exact: true })).toBeVisible();
  expect(sourceRequests).toEqual([]);
});

test("the icon sidebar respects roles, reduced motion and unavailable browser storage", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.addInitScript(() => {
    const { getItem, setItem } = Storage.prototype;
    Storage.prototype.getItem = function (key) {
      if (key === "catalog.sidebarCollapsed") throw new DOMException("Storage disabled");
      return getItem.call(this, key);
    };
    Storage.prototype.setItem = function (key, value) {
      if (key === "catalog.sidebarCollapsed") throw new DOMException("Storage disabled");
      setItem.call(this, key, value);
    };
  });
  await page.goto("/#/home");
  const nav = page.getByRole("navigation", { name: "Workspace navigation" });
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(page.locator(".app")).toHaveCSS("transition-duration", "0s");
  await expect(nav.getByRole("link", { name: "Agent runs" })).toBeVisible();
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("m.chen");
  await expect(nav.getByRole("link", { name: "Agent runs" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "Knowledge Studio" })).toHaveCount(0);
  await nav.getByRole("link", { name: "Ask", exact: true }).click();
  await expect(page.getByRole("button", { name: "Expand sidebar" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Collapse sidebar" })).toBeVisible();
});

test("a dropdown of the header is one control: a click anywhere opens it, and its ring goes round its name and its value", async ({ page }) => {
  await page.goto("/#/home");
  const header = page.getByRole("banner");
  const dropdown = (name: string) => header.getByRole("combobox", { name, exact: true });
  for (const name of ["Domain", "Change set", "Persona"]) {
    await expect(dropdown(name)).toHaveCSS("cursor", "pointer");
    // The select lies over all that is drawn, so its name and its arrow open the list as its value does.
    expect(await dropdown(name).evaluate(select => {
      const control = select.parentElement!.getBoundingClientRect();
      return [control.left + 4, control.left + control.width / 2, control.right - 4]
        .every(x => document.elementFromPoint(x, control.top + control.height / 2) === select);
    })).toBe(true);
  }
  const ring = (name: string) => dropdown(name).evaluate(select => getComputedStyle(select.parentElement!).outlineStyle);
  await header.getByRole("link").first().focus();
  await page.keyboard.press("Tab");
  await expect(dropdown("Domain")).toBeFocused();
  expect([await ring("Domain"), await ring("Change set")]).toEqual(["solid", "none"]);
  await page.keyboard.press("Tab");
  await expect(dropdown("Change set")).toBeFocused();
  expect([await ring("Domain"), await ring("Change set")]).toEqual(["none", "solid"]);
  // The product's name keeps clear of the first of them for as long as the header is one row.
  for (const width of [1201, 1280, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    expect(await header.evaluate(node => {
      const name = document.createRange();
      name.selectNodeContents(node.querySelector(".brand")!);
      return node.querySelector(".switcher")!.getBoundingClientRect().left - name.getBoundingClientRect().right;
    })).toBeGreaterThan(8);
  }
});

test("opens mobile navigation and creates a draft with the keyboard", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#/home");
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
  await expect(navigation).toBeHidden();
  await menu.click();
  await expect(navigation).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await menu.click();
  await navigation.getByRole("link", { name: "Change sets", exact: true }).click();
  await expect(navigation).toBeHidden();
  await expect(page.getByRole("heading", { name: "Change sets", exact: true })).toBeVisible();

  const open = page.getByRole("button", { name: "New change set" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "New change set" });
  const titleField = dialog.getByLabel("Change set title");
  await expect(titleField).toBeFocused();
  await titleField.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();
  await open.click();
  await titleField.fill("Draft from the header");
  await titleField.press("Enter");
  await expect(dialog).toBeHidden();
  const review = page.getByRole("banner").getByRole("link", { name: "Review" });
  await review.click();
  await expect(page.getByRole("main").getByLabel("Change set title")).toHaveValue("Draft from the header");
});

test("a business owner reads a routed question with its brief and accepts the change that waits on it", async ({ page, request }) => {
  const owner = { "X-User": "a.patel", "X-Role": "business_owner" };
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Row meaning of a license" } }));
  const domain = `owner_${randomUUID().slice(0, 8)}`;
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Owner review" } } }));
  const { dataset_id: id } = await json(await request.post("/api/technical/publish", { headers: developer,
    data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  const dataset = (await json(await request.get(`/api/model/dataset/${id}`, { params: { cs } }))).body;
  const meaning = `One license a producer holds in one state (${randomUUID().slice(0, 8)})`;
  const { proposal } = await json(await request.post("/api/edit", { headers: developer, data: { kind: "dataset", cs_id: cs, element_id: id,
    base: dataset, after: { ...dataset, row_meaning: meaning }, needs_confirmation_by: "business_owner" } }));
  const text = `Does one row of ${dataset.label} stand for one license in one state? (${randomUUID().slice(0, 8)})`;
  await json(await request.post("/api/questions", { headers: developer, data: { about: `dataset:${id}`, ask_role: "business_owner", text,
    background: "The row meaning below was drafted from the data. It decides how licenses are counted.",
    evidence: ["The license ID is different in every row."], technical: "PRODUCER_LICENSES.AGENT_AGENCY_LIC_ID_C",
    options: [{ label: "Yes, one license in one state", effect: "The drafted row meaning can be accepted." }, "No"],
    blocking: true, cs_id: cs, proposals: [proposal.id] } }));
  await page.addInitScript(cs => localStorage.setItem("local.csId", cs), cs);

  await page.goto("/#/home");
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("a.patel");
  const card = page.locator(".question-card").filter({ hasText: text });
  await expect(card.getByRole("heading", { name: text })).toBeVisible();
  await expect(card).toContainText("j.doe asked the business owner");
  await expect(card).toContainText("Answer required");
  await expect(card).toContainText("It decides how licenses are counted.");
  await expect(card).toContainText("The license ID is different in every row.");
  // Physical names stay behind the disclosure until it is opened.
  await expect(card.getByText("PRODUCER_LICENSES.AGENT_AGENCY_LIC_ID_C")).toBeHidden();
  await expect(card.locator(".proposal")).toContainText(meaning);
  await expect(card.getByRole("link", { name: proposal.id })).toHaveAttribute("href", `#/changesets/${cs}?proposal=${proposal.id}`);
  const results = await new AxeBuilder({ page }).include(".question-card").analyze();
  expect(results.violations.map(v => `${v.id}: ${v.nodes[0]?.target}`)).toEqual([]);

  await card.locator(".proposal").getByRole("button", { name: "Accept" }).click();
  await expect.poll(async () => (await json(await request.get(`/api/changesets/${cs}`, { headers: owner, params: { full: false } })))
    .proposals.find((p: any) => p.id === proposal.id).status).toBe("accepted");
  await card.getByRole("button", { name: /^Yes, one license in one state/ }).click();
  await expect(card.getByRole("textbox", { name: "Your answer" })).toHaveValue("Yes, one license in one state");
  await card.getByRole("button", { name: "Answer", exact: true }).click();
  await expect(card).toHaveCount(0);
  const asked = (await json(await request.get("/api/questions", { params: { about: `dataset:${id}`, status: "answered" } }))).items;
  expect(asked.find((q: any) => q.text === text)).toMatchObject({ answer: "Yes, one license in one state", answered_by: "a.patel" });
});
