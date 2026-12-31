import { expect, test, type APIResponse } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

test("edits domain example questions on separate lines and saves only nonblank questions", async ({ page, request }) => {
  const domain = "domain_questions";
  const title = "Domain questions";
  const first = "Fetch licenses for 10000049";
  const second = "Which licenses are active?";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title } }));
  await json(await request.post("/api/edit", { headers: developer, data: {
    kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: title, ai_context: { examples: [first] } },
  } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });

  await page.goto("/#/domain");
  const main = page.getByRole("main");
  const questions = main.getByRole("textbox", { name: "Example questions (one per line)" });
  const save = main.getByRole("button", { name: "Save to change set" });
  await expect(questions).toHaveValue(first);
  await questions.press("End");
  await questions.press("Enter");
  await expect(questions).toHaveValue(`${first}\n`);
  await page.keyboard.insertText("  ");
  await questions.press("Enter");
  await page.keyboard.insertText(second);
  await questions.press("Enter");
  await expect(questions).toHaveValue(`${first}\n  \n${second}\n`);

  await save.click();
  const saved = `${first}\n${second}`;
  await expect(questions).toHaveValue(saved);
  await expect(save).toBeHidden();
  await page.reload();
  await expect(questions).toHaveValue(saved);

  await questions.fill("");
  await main.getByRole("button", { name: "Discard" }).click();
  await expect(questions).toHaveValue(saved);
  await expect(save).toBeHidden();
});

test("the address of an object opens it in the domain that owns it", async ({ page, request }) => {
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Two domains" } }));
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", { headers: developer, data: { kind, cs_id: cs, element_id: after.name, after } }));
  await edit("domain", { name: "a_open", label: "Open domain" });
  await edit("domain", { name: "z_owner", label: "Owning domain" });
  await edit("dataset", { name: "ad_licenses", label: "Ad licenses", domain: "z_owner", row_meaning: "One license row", connection: "local",
    source: "PRODUCER_LICENSES", primary_key: ["license_id"], fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } }] });
  await edit("metric", { name: "ad_count", label: "Counted licenses", domain: "z_owner", dataset: "ad_licenses", datatype: "Integer",
    expression: { sql: "COUNT(ad_licenses.license_id)" } });
  await page.addInitScript(cs => {
    localStorage.setItem("local.csId", cs);
    if (!localStorage.getItem("local.domain")) localStorage.setItem("local.domain", "a_open");
  }, cs);

  await page.goto("/#/metrics/ad_count");
  const domain = page.getByRole("banner").getByRole("combobox", { name: "Domain" });
  await expect(page.getByRole("main").getByRole("heading", { name: /^Counted licenses/ })).toBeVisible();
  await expect(domain).toHaveValue("z_owner");
  // The person can still leave it for another one.
  await domain.selectOption("a_open");
  await expect(page).toHaveURL(/#\/home$/);
  await expect(domain).toHaveValue("a_open");
});

test("keeps one relationship per set of matched fields", async ({ page, request }) => {
  const domain = "one_match";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "One match" } }));
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", { headers: developer, data: { kind, cs_id: cs, element_id: after.name, after } }));
  await edit("domain", { name: domain, label: "One match" });
  await edit("dataset", {
    name: "om_licenses", label: "Om licenses", domain, row_meaning: "One license row", connection: "local",
    source: "PRODUCER_LICENSES", primary_key: ["license_id"],
    fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } },
             { name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } },
             { name: "status", label: "Status", expression: { sql: "LIC_STATUS_C" } }],
  });
  await edit("dataset", {
    name: "om_producers", label: "Om producers", domain, row_meaning: "One producer", connection: "local",
    source: "PRODUCER_KEY", primary_key: ["producer_id"],
    fields: [{ name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } }],
  });
  // Named as the form would name a new relationship between these datasets, as a seeded foreign key is.
  await edit("relationship", {
    name: "om_licenses_to_om_producers", label: "Held by", domain, from: "om_licenses", to: "om_producers",
    from_columns: ["producer_id"], to_columns: ["producer_id"], cardinality: "many_to_one", join_type: "left_outer",
  });
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const relationships = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements.relationship;
  const ours = async () => Object.values<any>(await relationships()).filter(r => r.domain === domain);

  await page.goto("/#/model");
  const canvas = page.getByRole("region", { name: "Dataset relationships diagram" });
  const handle = (dataset: string, side: "source" | "target", field: string) =>
    canvas.locator(".ds-node").filter({ hasText: dataset }).locator(`.react-flow__handle.${side}[data-handleid="${field}"]`);
  const drag = async (from: ReturnType<typeof handle>, to: ReturnType<typeof handle>) => {
    const a = (await from.boundingBox())!, b = (await to.boundingBox())!;
    await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
    await page.mouse.down();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 10 });
    await page.mouse.up();
  };
  await expect(handle("Om producers", "target", "producer_id")).toBeVisible();

  // Dragging between fields that a relationship already matches opens that relationship.
  await drag(handle("Om licenses", "source", "producer_id"), handle("Om producers", "target", "producer_id"));
  await expect(page.getByRole("dialog", { name: "Relationship: Held by" })).toBeVisible();
  await page.keyboard.press("Escape");

  // Different fields between the same datasets make a second relationship under a free name.
  await drag(handle("Om licenses", "source", "status"), handle("Om producers", "target", "producer_id"));
  const created = page.getByRole("dialog", { name: "New relationship from Om licenses" });
  await created.getByRole("button", { name: "Add to change set" }).click();
  await expect(created).toBeHidden();
  await expect.poll(async () => (await ours()).map(r => [r.name, r.from_columns[0]]).sort()).toEqual([
    ["om_licenses_to_om_producers", "producer_id"], ["om_licenses_to_om_producers_2", "status"]]);

  // A new relationship on fields already matched replaces that relationship, from either side.
  await page.goto("/#/relationships");
  await page.getByRole("main").getByRole("button", { name: "+ Relationship" }).click();
  const form = page.getByRole("dialog", { name: "New relationship" });
  await form.getByLabel("From dataset").selectOption("om_producers");
  await form.getByRole("combobox", { name: "Related dataset" }).selectOption("om_licenses");
  await form.getByLabel("Om producers field").selectOption("producer_id");
  await form.getByLabel("Om licenses field").selectOption("producer_id");
  await form.getByLabel("no, each is matched by one only").check();
  await form.getByRole("button", { name: "Add to change set" }).click();
  await expect.poll(async () => (await ours()).map(r => [r.name, r.from_columns[0], r.cardinality]).sort()).toEqual([
    ["om_licenses_to_om_producers", "producer_id", "one_to_one"], ["om_licenses_to_om_producers_2", "status", "many_to_one"]]);
  expect((await relationships()).om_licenses_to_om_producers.label).toBe("Held by");
});

test("model on the canvas, then edit an object as YAML and review the diff", async ({ page, request }) => {
  const domain = "modeling_canvas";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Canvas modeling" } }));
  const edit = async (kind: string, after: { name: string; [key: string]: unknown }) =>
    json(await request.post("/api/edit", { headers: developer, data: { kind, cs_id: cs, element_id: after.name, after } }));
  await edit("domain", { name: domain, label: "Canvas modeling" });
  await edit("dataset", {
    name: "canvas_licenses", label: "Canvas licenses", domain, row_meaning: "One license row", connection: "local",
    source: "PRODUCER_LICENSES", primary_key: ["license_id"],
    fields: [{ name: "license_id", label: "License ID", expression: { sql: "AGENT_AGENCY_LIC_ID_C" } },
             { name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } },
             { name: "status", label: "Status", expression: { sql: "LIC_STATUS_C" } }],
  });
  await edit("dataset", {
    name: "canvas_producers", label: "Canvas producers", domain, row_meaning: "One producer", connection: "local",
    source: "PRODUCER_KEY", primary_key: ["producer_id"],
    fields: [{ name: "producer_id", label: "Producer", expression: { sql: "PRODUCER_USERID_C" } }],
  });
  await edit("relationship", {
    name: "canvas_license_producer", label: "License held by producer", domain, from: "canvas_licenses", to: "canvas_producers",
    from_columns: ["producer_id"], to_columns: ["producer_id"], cardinality: "many_to_one", join_type: "left_outer",
  });
  await edit("metric", {
    name: "canvas_terminated", label: "Terminated licenses", domain, dataset: "canvas_licenses",
    expression: { sql: "COUNT(canvas_licenses.license_id) FILTER (WHERE canvas_licenses.status = '7011')" }, datatype: "Integer",
  });
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));

  await page.goto("/#/model");
  const canvas = page.getByRole("region", { name: "Dataset relationships diagram" });
  const licenses = canvas.locator(".ds-node").filter({ hasText: "Canvas licenses" });
  await expect(licenses).toContainText("Σ Terminated licenses");
  // `from` is the many side: a fork there, and an optional one at the producer end because unmatched rows are kept.
  const edge = canvas.locator(".react-flow__edge-path").first();
  await expect(edge).toHaveAttribute("marker-start", /card-many/);
  await expect(edge).toHaveAttribute("marker-end", /card-optional/);

  // Moving a dataset saves the layout for the domain on the server.
  const head = canvas.locator(".ds-node").filter({ hasText: "Canvas producers" }).locator(".ds-node-head");
  const box = (await head.boundingBox())!;
  const saved = page.waitForResponse(r => r.url().includes(`/api/layout/${domain}`) && r.request().method() === "PUT");
  await page.mouse.move(box.x + 20, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + 80, box.y + 120, { steps: 8 });
  await page.mouse.up();
  await saved;
  const layout = await json(await request.get(`/api/layout/${domain}`));
  expect(Object.keys(layout.positions)).toContain("canvas_producers");

  // Selecting a dataset opens its properties, YAML and JSON beside the canvas.
  await licenses.locator(".ds-node-head").click();
  const panel = page.getByRole("complementary", { name: "Selected object" });
  await expect(panel.getByRole("heading", { name: /Canvas licenses/ })).toBeVisible();
  await expect(panel).toContainText("One license row");
  await panel.getByRole("button", { name: "YAML", exact: true }).click();
  await expect(panel.getByRole("textbox", { name: "Dataset canvas_licenses (YAML)" })).toContainText("apiVersion: catalog/v2");
  await panel.getByRole("button", { name: "JSON", exact: true }).click();
  await expect(panel.getByRole("textbox", { name: "Dataset canvas_licenses (JSON)" })).toContainText('"kind": "Dataset"');

  // A relationship opens the same panel, with its own editor one click away.
  await panel.getByRole("button", { name: "Close object panel" }).click();
  await expect(panel).toBeHidden();
  // The edge label sits in SVG; a click event on the edge is what xyflow handles.
  await canvas.locator(".react-flow__edge").first().dispatchEvent("click");
  await expect(panel.getByRole("heading", { name: /License held by producer/ })).toBeVisible();
  await expect(panel).toContainText("Kept (Canvas licenses rows without a match stay)");
  await panel.getByRole("button", { name: "Edit relationship" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");

  // The metrics page edits the same object as text: problems are reported before saving.
  const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
  await navigation.getByRole("link", { name: "Metrics", exact: true }).click();
  const main = page.getByRole("main");
  await main.getByRole("link", { name: "Terminated licenses", exact: true }).click();
  await expect(page).toHaveURL(/#\/metrics\/canvas_terminated$/);
  await main.getByRole("button", { name: "YAML", exact: true }).click();
  const editor = main.getByRole("textbox", { name: "Metric canvas_terminated (YAML)" });
  await expect(editor).toContainText("FILTER");
  const { text } = await json(await request.get("/api/yaml/metric/canvas_terminated", { params: { cs } }));
  await editor.fill(text.replace("label: Terminated licenses", "label: [unclosed"));
  await expect(main.getByText(/problem\(s\) to fix before saving/)).toBeVisible();
  await expect(main.getByRole("button", { name: "Save as proposals" })).toBeDisabled();
  await editor.fill(text.replace("canvas_licenses.status", "canvas_licenses.nope"));
  await expect(main.getByText(/Field 'nope' not in Canvas licenses/).first()).toBeVisible();
  await editor.fill(text.replace("label: Terminated licenses", "label: Terminated license count"));
  await expect(main.getByText("Update Metric canvas_terminated (1 change)")).toBeVisible();
  await main.getByRole("button", { name: "Save as proposals" }).click();
  await expect(main.getByRole("link", { name: "Terminated license count", exact: true })).toBeVisible();

  await page.goto(`/#/changesets/${cs}`);
  await page.getByRole("button", { name: "YAML diff", exact: true }).click();
  const diff = page.getByRole("region", { name: "Changes to metric canvas_terminated" });
  await expect(diff).toContainText("Terminated license count");

  // Objects are edited in place on their list pages: a metric's properties, a relationship, a new value mapping.
  const model = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements;
  await navigation.getByRole("link", { name: "Metrics", exact: true }).click();
  await main.getByRole("link", { name: "Terminated license count", exact: true }).click();
  await expect(main.getByRole("region", { name: "Metric Terminated license count" })).toBeVisible();
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/metric.png`, fullPage: true });
  await main.getByLabel("Business description").fill("Licenses whose status is terminated.");
  await main.getByRole("group", { name: "Synonyms" }).getByRole("textbox").fill("ended licenses,");
  await main.getByRole("button", { name: "Save to change set" }).click();
  await expect(main.getByRole("button", { name: "Save to change set" })).toBeDisabled();
  expect((await model()).metric.canvas_terminated).toMatchObject({ description: "Licenses whose status is terminated.",
    ai_context: { synonyms: ["ended licenses"] } });

  await navigation.getByRole("link", { name: "Relationships", exact: true }).click();
  await main.getByRole("link", { name: "License held by producer", exact: true }).click();
  await expect(main.getByRole("region", { name: "Relationship License held by producer" })).toBeVisible();
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/relationship.png`, fullPage: true });
  await main.getByLabel("Business description").fill("The producer who holds the license.");
  await main.getByRole("button", { name: "Save to change set" }).click();
  await expect.poll(async () => (await model()).relationship.canvas_license_producer.description).toBe("The producer who holds the license.");

  await navigation.getByRole("link", { name: "Value mappings", exact: true }).click();
  await main.getByRole("button", { name: "+ Value mapping" }).click();
  await page.getByRole("dialog", { name: "New value mapping" }).getByLabel("Name").fill("Canvas status codes");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(main.getByText("New value mapping")).toBeVisible();
  await main.getByRole("button", { name: "+ Add code" }).click();
  await main.getByLabel("Stored code").fill("7011");
  await main.getByLabel("Business label for 7011").fill("Terminated");
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/new-mapping.png`, fullPage: true });
  await main.getByRole("button", { name: "Create in change set" }).click();
  await expect(page).toHaveURL(/#\/values\/canvas_status_codes$/);
  expect((await json(await request.get("/api/model/value_mapping/canvas_status_codes", { params: { cs } }))).body).toMatchObject({ domain, label: "Canvas status codes",
    values: [{ value: "7011", label: "Terminated" }] });

  for (const [link, heading] of [["Relationships", "Relationships"], ["Value mappings", "Value mappings"], ["Verified queries", "Verified queries"]]) {
    await navigation.getByRole("link", { name: link, exact: true }).click();
    await expect(main.getByRole("heading", { level: 1, name: heading, exact: true })).toBeVisible();
  }
  await expect(main.getByText("No verified queries yet.", { exact: false })).toBeVisible();
  expect(errors).toEqual([]);
});

test("a save that clashes with someone else's newer change says who changed what and reloads it", async ({ page, request }) => {
  const domain = "domain_clash";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Clash" } }));
  const opened = { name: domain, label: "Clash", ai_context: { examples: ["First question"] } };
  await json(await request.post("/api/edit", { headers: developer, data: { kind: "domain", cs_id: cs, element_id: domain, after: opened } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  await page.goto("/#/domain");
  const main = page.getByRole("main");
  const questions = main.getByRole("textbox", { name: "Example questions (one per line)" });
  await expect(questions).toHaveValue("First question");

  // A colleague saves the same field from the version this page loaded.
  const owner = { "X-User": "a.patel", "X-Role": "business_owner" };
  await json(await request.post("/api/edit", { headers: owner, data: { kind: "domain", cs_id: cs, element_id: domain,
    base: opened, after: { ...opened, ai_context: { examples: ["Their question"] } } } }));

  await questions.fill("My question");
  await main.getByRole("button", { name: "Save to change set" }).click();
  const alert = page.locator(".toasts").getByRole("alert");
  await expect(alert).toContainText('Domain "Clash" › AI context example questions was changed by a.patel at ');
  await expect(alert).toContainText("Reload to see the current version, then make your edit again.");
  await alert.getByRole("button", { name: "Reload" }).click();
  await expect(alert).toBeHidden();
  await expect(questions).toHaveValue("Their question");
});

test("chooses a domain's default ID field and a concept's bindings from lists the server searches", async ({ page, request }) => {
  const domain = "picker_domain";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Pickers" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Picker domain" } } }));
  const { dataset_id: id } = await json(await request.post("/api/technical/publish", { headers: developer,
    data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  const model = async () => (await json(await request.get("/api/model", { params: { cs } }))).elements;
  // The index names the dataset; its fields come with the whole element.
  expect((await model()).dataset[id].fields).toBeUndefined();
  const dataset = (await json(await request.get(`/api/model/dataset/${id}`, { params: { cs } }))).body;
  const field = dataset.fields.find((f: any) => f.expression.sql === "LIC_STATUS_C");
  const option = `${dataset.label} › ${field.label}`;
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });

  await page.goto("/#/domain");
  const main = page.getByRole("main");
  const choice = main.getByRole("combobox", { name: "Default field for IDs in questions" });
  await expect(choice).toHaveValue("");
  // A list that fits is a plain select; the box that narrows a long one is covered at scale in model-scale.spec.ts.
  await expect(choice.getByRole("option", { name: option })).toBeAttached();
  await expect(main.getByRole("searchbox", { name: "Find default field for ids in questions" })).toHaveCount(0);
  await choice.selectOption({ label: option });
  await main.getByRole("button", { name: "Save to change set" }).click();
  await expect.poll(async () => (await model()).domain[domain].identifier_default?.field).toBe(`${id}.${field.name}`);
  // The choice stays listed when the page is opened again with nothing typed.
  await page.reload();
  await expect(choice).toHaveValue(`${id}.${field.name}`);

  await page.goto(`/#/studio/create/concept?name=Picker+concept&cs=${cs}`);
  await main.getByLabel("Business description").fill("A status a license can have.");
  const bindings = main.getByRole("listbox", { name: "Catalog bindings" });
  await expect(bindings.getByRole("option", { name: option })).toBeAttached();
  await bindings.selectOption({ label: option });
  await main.getByRole("button", { name: "Create in change set" }).click();
  await expect.poll(async () => (await model()).concept.picker_concept?.bindings).toEqual([`dataset:${id}/fields/${field.name}`]);
});
