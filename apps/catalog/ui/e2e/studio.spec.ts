import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { fileURLToPath } from "node:url";

test("resume a saved import after the analysis request fails", async ({page}) => {
  await page.goto("/#/studio/import");
  await page.getByLabel("Session name").fill("Saved import recovery");
  await page.getByLabel("Business question 1").fill("Which producer IDs appear in the source?");
  await page.getByLabel("SQL 1").fill("SELECT PRODUCER_USERID_C FROM dbo.PRODUCER_LICENSES");
  await page.route("**/api/studio/sessions/*/analyze", route =>
    route.fulfill({ status: 503, json: {detail: "Service temporarily unavailable"} }), { times: 1 });
  await page.getByRole("button", {name:"Analyze queries"}).click();
  await expect(page.getByRole("heading", {name:"Saved import recovery"})).toBeVisible();
  await expect(page.getByText(/Queries saved. Analysis request failed/)).toBeVisible();
  await expect(page.getByText("0 of 1 queries analyzed")).toBeVisible();
  await page.getByRole("button", {name:"Analyze queries"}).click();
  await expect(page.getByText("1 of 1 queries analyzed")).toBeVisible();
});

test("the upload format is documented and a CSV carries label and AI context", async ({page}) => {
  await page.goto("/#/studio/import");
  await expect(page.getByText(/Upload a CSV with the columns/)).toBeVisible();
  await page.getByRole("button", {name: "File format"}).click();
  await expect(page.getByRole("table", {name: "Upload columns"})).toContainText("ai_context");
  const saved = page.waitForEvent("download");
  await page.getByRole("button", {name: "Download CSV template"}).click();
  expect((await saved).suggestedFilename()).toBe("verified_queries.csv");
  await page.locator('input[type="file"]').setInputFiles(fileURLToPath(new URL("../../../../samples/producer_licensing/studio_queries.csv", import.meta.url)));
  await expect(page.getByLabel("Label 1")).toHaveValue("Georgia licenses");
  await expect(page.getByLabel("Business question 3")).toHaveValue(/terminated between September and December 2025/);
  await expect(page.getByLabel("AI context 2")).toHaveValue(/status code is A/);
  expect((await new AxeBuilder({page}).include(".studio").analyze()).violations).toEqual([]);
});

test("review both imported queries, restore the session, publish and answer", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto("/#/studio");
  await expect(page.getByRole("heading", {name:"Knowledge Studio"})).toBeVisible();
  expect((await new AxeBuilder({page}).include(".studio").analyze()).violations).toEqual([]);
  await page.getByRole("link", {name:"Add queries"}).click();
  await page.getByLabel("Session name").fill("Producer licensing reports");
  await page.locator('input[type="file"]').setInputFiles(fileURLToPath(new URL("../../../../samples/producer_licensing/studio_queries.json", import.meta.url)));
  await expect(page.getByLabel("Business question 2")).toHaveValue(/line-of-authority/);
  await page.getByRole("button", {name:"Analyze queries"}).click();
  await expect(page.getByText("2 of 2 queries analyzed")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", {name:"Producer licensing reports"})).toBeVisible();
  await page.getByRole("link", {name:"Findings",exact:true}).click();
  // A distinct-tuple count becomes a distinct dataset of the tuples plus a COUNT(*) metric over it.
  await expect(page.getByRole("table")).toContainText("Distinct");
  await expect(page.getByRole("table")).toContainText("Metric");
  await page.getByRole("button",{name:"Select all findings"}).click();
  await page.getByRole("button",{name:/Stage selected/}).click();
  await expect(page.getByText(/objects in draft/)).toBeVisible();
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("a.patel");
  await page.getByRole("navigation",{name:"Modeling stages"}).getByRole("link",{name:/Review/}).click();
  const queue = page.getByRole("navigation",{name:"Decision queue"});
  await expect(queue).toBeVisible();
  const count = await queue.getByRole("link").count();
  expect(count).toBeGreaterThan(2);
  for (let i = 0; i < count; i++) {
    await queue.getByRole("link").nth(i).click();
    await expect(queue.getByRole("link").nth(i)).toHaveAttribute("aria-current","true");
    const card = page.locator(".decision-card");
    const title = await card.getByRole("heading").textContent();
    if (title?.includes("What constitutes one counted record")) {
      await card.getByText("Allow grouping by a counting field").click();
      await card.getByRole("checkbox",{name:"Lic juris id"}).check();
    }
    if (title?.includes("Producer userid")) await card.getByLabel("Require a caller input").check();
    await card.getByRole("button",{name:"Save decision"}).click();
    await expect(queue.getByRole("link").nth(i)).toContainText("Resolved");
  }
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("r.kim");
  await page.getByRole("link",{name:"Validate",exact:true}).click();
  await page.getByRole("button",{name:"Run validation"}).click();
  await expect(page.getByRole("table")).toContainText("Fully modeled");
  await page.getByRole("link",{name:"How many active agent licenses are there?"}).click();
  await expect(page.getByText(/Reference count/)).toContainText("Compiled count 2");
  await expect(page.getByText(/Group by lic_juris_id_c/)).toContainText("Passed");
  await page.getByRole("link",{name:/Show licensing and line-of-authority/}).click();
  await expect(page.getByText(/SQLite read transaction/)).toContainText("15 result rows");
  await page.getByRole("link",{name:"Publish",exact:true}).click();
  await page.getByRole("button",{name:"Approve this revision"}).click();
  await page.getByRole("button",{name:"Publish model"}).click();
  await expect(page.getByRole("heading",{name:/Published in catalog v/})).toBeVisible();
  await page.getByRole("link",{name:"Open query library"}).click();
  await page.getByRole("link",{name:/How many active agent/}).click();
  await page.getByText("Dependencies and impact", {exact:true}).click();
  await page.getByRole("button",{name:"Show diagram"}).click();
  const graph = page.getByRole("region",{name:"Dependency diagram"});
  await graph.getByRole("button",{name:/^Expand dependencies of /}).first().click();
  await expect(graph.getByRole("button",{name:/^Collapse dependencies of /})).toBeVisible();
  await expect(page.getByText(/Showing .+ related definitions at the next level|no further dependencies in this direction/)).toBeVisible();
  await page.getByRole("button",{name:"Show list"}).click();
  await page.getByRole("link", {name:"Ask",exact:true}).click();
  const question = page.locator("form.question-bar");
  const answer = page.locator(".chat-turn.assistant").last();
  await question.getByLabel("Business question").fill("How many active agent licenses are there?");
  await question.getByRole("button", {name: "Ask"}).click();
  await expect(page.locator("main")).toContainText("published_recipe");
  await expect(page.locator("main tbody td").last()).toHaveText("2");
  await expect(answer.locator(".routing-line")).toContainText("matches an approved wording");
  // Another wording offers the approved question first; it runs once chosen.
  await question.getByLabel("Business question").fill("Count the active agent licenses");
  await question.getByRole("button", {name: "Ask"}).click();
  const offer = page.getByRole("region", {name: "Did you mean…"});
  await expect(offer).toContainText("How many active agent licenses are there?");
  expect((await new AxeBuilder({page}).include("main").analyze()).violations).toEqual([]);
  await offer.getByRole("button", {name: "Run this query"}).first().click();
  await expect(answer.locator(".routing-line")).toContainText("You chose this verified query");
  await expect(page.locator("main tbody td").last()).toHaveText("2");
  // A new wording forgets the choice and offers the approved question again; declining answers from datasets.
  await question.getByLabel("Business question").fill("Count active agent licenses");
  await question.getByRole("button", {name: "Ask"}).click();
  await page.getByRole("button", {name: "None of these, answer from the catalog"}).click();
  await expect(offer).toBeHidden();
  await expect(answer.getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await expect(answer).not.toContainText("published_recipe");
  // Earlier questions stay in the conversation with their answers.
  await expect(page.locator(".chat-turn.user")).toHaveCount(3);
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#/studio");
  await expect(page.getByRole("heading",{name:"Knowledge Studio"})).toBeVisible();
  expect(await page.locator(".studio").evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  expect(errors).toEqual([]);
});

test("edit a terminated-license finding, visit its field and return to the same draft", async ({ page, request }) => {
  page.setDefaultTimeout(5000);
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const cs = await (await request.post("/api/changesets", {data:{title:"License count edits"}})).json();
  const domain = "license_count_review", dataset = "termination_license_rows";
  const edit = async (kind: string, after: any) => {
    const res = await request.post("/api/edit",{data:{kind,cs_id:cs.id,element_id:after.name,after}});
    expect(res.ok(),await res.text()).toBeTruthy();
  };
  await edit("domain",{name:domain,label:"License count review"});
  await edit("dataset",{name:dataset,label:"License rows",domain,row_meaning:"One imported license observation",
    connection:"local",source:"PRODUCER_LICENSES",fields:[
      {name:"license_id",expression:{sql:"AGENT_AGENCY_LIC_ID_C"},label:"License identifier"},
      {name:"status",expression:{sql:"LIC_STATUS_C"},label:"License status"}]});
  await page.goto("/");
  await page.evaluate(({cs,domain})=>{
    localStorage.setItem("local.csId",cs); localStorage.setItem("local.domain",domain);
  },{cs:cs.id,domain});
  await page.reload();
  await page.goto("/#/studio");
  await page.getByRole("link",{name:"Create object"}).click();
  await page.getByLabel("Object type").selectOption("metric");
  await page.getByLabel("Name",{exact:true}).fill("Terminated status");
  await page.getByRole("button",{name:"Open editor"}).click();
  await page.getByLabel("Measured over").selectOption(dataset);
  const handwritten = `COUNT(${dataset}.license_id) FILTER (WHERE ${dataset}.status = '7011')`;
  await page.getByLabel("Expression").fill(handwritten);
  await page.getByRole("button",{name:"Create in change set"}).click();
  await expect(page.getByRole("button",{name:"Save to change set"})).toBeDisabled();
  const draft = async ()=>(await (await request.get("/api/model",{params:{cs:cs.id}})).json()).elements;
  expect((await draft()).metric.terminated_status.expression.sql).toBe(handwritten);

  const title="Fetch terminated license counts";
  const sql="-- Fetch terminated license counts\nselect count(AGENT_AGENCY_LIC_ID_C) from dbo.PRODUCER_LICENSES\nwhere LIC_STATUS_C in ('7011')";
  await page.goto("/#/query");
  await expect(page.getByRole("heading",{name:"Add queries"})).toBeVisible();
  await page.getByLabel("SQL 1").fill(sql);
  await page.getByRole("combobox",{name:"Dialect",exact:true}).selectOption("tsql");
  await expect(page.getByLabel("Business question 1")).toHaveValue(title);
  await page.getByRole("button",{name:"Preview rows"}).click();
  await expect(page.getByRole("region",{name:"Query preview"}).getByRole("cell")).toHaveText("2");
  await page.getByRole("button",{name:"Inspect SQL evidence"}).click();
  await page.getByRole("link",{name:"Open License identifier",exact:true}).first().click();
  await expect(page.locator('[id="catalog-fields/license_id"]')).toBeFocused();
  await page.getByRole("link",{name:"Return to SQL evidence"}).click();
  await expect(page.locator(".finding:focus")).toContainText("COUNT");
  await page.getByRole("link",{name:/Review proposed License rows licen.*status/i}).first().click();
  await expect(page.getByRole("button",{name:"Create in change set"})).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Name",{exact:true})).toBeVisible();
  await page.getByRole("link",{name:"Return to SQL evidence"}).click();
  expect(Object.keys((await draft()).value_mapping)).not.toContain(dataset+"_status");
  await page.getByRole("link",{name:/Review proposed License rows licen.*status/i}).first().click();
  await page.getByLabel("Name",{exact:true}).fill("License status codes");
  await page.getByRole("button",{name:"Create in change set"}).click();
  await expect(page.getByRole("heading",{name:"License status codes",exact:true}).first()).toBeVisible();
  await page.getByRole("link",{name:"Return to SQL evidence"}).click();
  await expect(page.locator(".finding:focus")).toContainText("License status codes");
  const whole=await (await request.get("/api/model/dataset/"+dataset,{params:{cs:cs.id}})).json();
  expect(whole.body.fields.find(f=>f.name==="status").value_mapping).toBe(dataset+"_status");

  await page.getByRole("link",{name:"Return to query editor"}).click();
  await expect(page.getByLabel("SQL 1")).toHaveValue(sql);
  await page.getByRole("button",{name:"Analyze queries"}).click();
  await expect(page.getByRole("heading",{name:title,exact:true})).toBeVisible();
  await expect(page.getByText("1 of 1 queries analyzed")).toBeVisible();
  await page.getByRole("link",{name:"Findings",exact:true}).click();
  await expect(page.getByRole("row").filter({hasText:"License rows"}).first()).toContainText("Reuse");
  await page.getByLabel("Knowledge type").selectOption("field");
  await expect(page.getByRole("link",{name:"Open License identifier",exact:true})).toBeVisible();
  await page.getByLabel("Knowledge type").selectOption("metric");
  const row=page.getByRole("row").filter({hasText:"Metric"});
  await row.getByRole("checkbox").check();
  const openMetric = row.getByRole("link",{name:/Review proposed/});
  await openMetric.click();
  const field=page.getByRole("link",{name:"License identifier",exact:true});
  await field.click();
  await expect(page.locator('[id="catalog-fields/license_id"]')).toBeFocused();
  await page.goBack();
  await expect(page.getByLabel("Expression")).toHaveValue(`COUNT(${dataset}.license_id) FILTER (WHERE ${dataset}.status IN ('7011'))`);
  await page.getByRole("link",{name:"Return to findings"}).click();
  await expect(row.getByRole("checkbox")).toBeChecked();
  await expect(page.getByLabel("Knowledge type")).toHaveValue("metric");
  await openMetric.click();
  await page.reload();
  await page.getByLabel("Business description").fill("Count each qualifying non-null license identifier.");
  await page.getByRole("button",{name:"Create in change set"}).click();
  await expect(page.getByRole("button",{name:"Save to change set"})).toBeDisabled();
  await page.getByRole("link",{name:"Return to findings"}).click();
  await expect(row.getByRole("link").first()).toBeFocused();
  await expect(row.getByRole("link",{name:/^Open /})).toBeVisible();
  const elements=await draft();
  const metric:any=Object.values(elements.metric).find((r:any)=>r.domain===domain && r.name!=="terminated_status");
  expect(metric.description).toBe("Count each qualifying non-null license identifier.");
  expect(metric.expression.sql).toContain("FILTER (WHERE");
  expect(elements.dataset[dataset].filter).toBeNull();
  expect(elements.dataset[dataset].row_meaning).toBe("One imported license observation");
  await page.getByLabel("Knowledge type").selectOption("verified_query");
  await page.getByRole("row").filter({hasText:title}).getByRole("checkbox").check();
  await page.getByRole("button",{name:/Stage selected/}).click();
  await expect(page.getByRole("row").filter({hasText:title}).getByRole("checkbox")).toBeDisabled();
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("a.patel");
  const nav=page.getByRole("navigation",{name:"Modeling stages"});
  await nav.getByRole("link",{name:/Review/}).click();
  const card=page.locator(".decision-card");
  await card.getByRole("button",{name:"Save decision"}).click();
  await expect(page.getByRole("navigation",{name:"Decision queue"})).toContainText("Resolved");
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("r.kim");
  await nav.getByRole("link",{name:"Validate"}).click();
  await page.getByRole("button",{name:"Run validation"}).click();
  await expect(page.getByRole("table")).toContainText("Fully modeled");
  await page.getByRole("link",{name:title,exact:true}).click();
  await expect(page.getByText(/Reference count/)).toContainText("Compiled count 2");
  await nav.getByRole("link",{name:"Publish"}).click();
  await page.getByRole("button",{name:"Approve this revision"}).click();
  await expect(page.getByRole("button",{name:"Publish model"})).toBeEnabled();
  const proposals=(await (await request.get("/api/changesets/"+cs.id+"?full=false")).json()).proposals;
  const manual=proposals.filter(p=>p.status==="pending");
  expect(manual.map(p=>p.element_id).sort()).toEqual([domain,dataset,dataset,dataset+"_status","terminated_status"].sort());
  const metricProposal=proposals.find(p=>p.kind==="metric" && p.element_id===metric.name);
  expect(metricProposal.status).not.toBe("pending");
  for(const proposal of manual) {
    const reviewed=await request.post("/api/proposals/"+proposal.id+"/decide",{data:{decision:"accept"},
      headers:{"X-User":"r.kim","X-Role":"reviewer"}});
    expect(reviewed.ok(),await reviewed.text()).toBeTruthy();
  }
  await page.getByRole("button",{name:"Publish model"}).click();
  await expect(page.getByRole("heading",{name:/Published in catalog v/})).toBeVisible();
  const answer=await (await request.post("/api/ask",{data:{question:title,domain}})).json();
  expect(answer.rows).toEqual([[2]]);
  expect(errors).toEqual([]);
});

test("carry a Studio assistant conversation from the business question into SQL and object editing", async ({ page }) => {
  const turns: { messages: {role: string; content: string}[]; session?: string; turn?: string; workbench?: {sql: string; question: string; dialect: string}; selection?: {kind: string; id: string} }[] = [];
  await page.route("**/api/assistant", async route => {
    turns.push(route.request().postDataJSON());
    await route.fulfill({ json: {
      reply: "Assistant reply " + turns.length,
      context_sections: [], tool_log: [], proposals: [], questions: [],
    } });
  });

  await page.goto("/#/studio");
  const toggle = page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true });
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  const thread = panel.getByRole("log", { name: "Assistant conversation" });
  const composer = panel.getByRole("textbox", { name: "Message to assistant" });
  const send = async (message: string, turn: number) => {
    await composer.fill(message);
    await panel.getByRole("button", { name: "Send", exact: true }).click();
    await expect(thread).toContainText("Assistant reply " + turn);
  };

  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await send("How should I define terminated license counts?", 1);
  expect(turns[0].workbench).toBeUndefined();
  await page.getByRole("link", { name: "Add queries", exact: true }).click();
  const question = "Count terminated license identifiers for the assistant walkthrough";
  const sql = "-- " + question + "\nSELECT count(AGENT_AGENCY_LIC_ID_C) FROM dbo.PRODUCER_LICENSES WHERE LIC_STATUS_C IN ('7011')";
  await page.getByLabel("SQL 1").fill(sql);
  await page.getByRole("combobox", { name: "Dialect", exact: true }).selectOption("tsql");
  await expect(thread).toContainText("Assistant reply 1");
  await send("Does this count repeated identifiers?", 2);
  expect(turns[1].workbench).toMatchObject({ sql, question, dialect: "tsql" });
  // The server keeps the conversation: the panel sends the new message alone, as the next turn of the same session.
  expect(turns[1].messages.map(message => message.content)).toEqual(["Does this count repeated identifiers?"]);
  expect([turns[0].turn, turns[1].turn]).toEqual(["1", "2"]);
  expect(turns[1].session).toBe(turns[0].session);

  await page.getByRole("button", { name: "Analyze queries", exact: true }).click();
  await expect(page.getByText("1 of 1 queries analyzed")).toBeVisible();
  await page.getByRole("link", { name: "Findings", exact: true }).click();
  const metric = page.getByRole("row").filter({ hasText: "Metric" });
  // Ask assistant opens the panel on the finding's query; nothing is sent until the user chooses a request.
  await metric.getByRole("button", { name: "Ask assistant", exact: true }).click();
  await expect(composer).toBeFocused();
  await expect(panel.getByText("Query · " + question)).toBeVisible();
  expect(turns).toHaveLength(2);
  await panel.getByRole("button", { name: "Explain this query", exact: true }).click();
  await expect(thread).toContainText("Assistant reply 3");
  expect(turns[2].messages.at(-1)?.content).toBe("Explain this query");
  expect(turns[2].workbench?.sql).toBe(sql);

  // The metric may already exist from an earlier publication, in which case the finding reuses it.
  await metric.getByRole("link", { name: /^(Review proposed|Open) Count of/ }).click();
  await expect(page.getByLabel("Expression")).toBeVisible();
  const description = "Count license identifiers present in rows with status 7011.";
  await page.getByLabel("Business description").fill(description);
  await expect(thread).toContainText("Assistant reply 3");
  await send("What should I check before saving this metric?", 4);
  expect(turns[3].workbench?.sql).toBe(sql);
  expect(turns[3].selection?.kind).toBe("metric");
  // Still the same conversation after moving from the question to SQL to a metric: its fourth turn.
  expect(turns[3].messages).toHaveLength(1);
  expect(turns[3]).toMatchObject({ session: turns[0].session, turn: "4" });
  await page.setViewportSize({ width: 390, height: 844 });
  await composer.press("Escape");
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByLabel("Business description")).toHaveValue(description);
  await toggle.click();
  await expect(composer).toBeFocused();
  await expect(thread).toContainText("Assistant reply 4");
  expect(await page.locator("body").evaluate(body => body.scrollWidth <= window.innerWidth)).toBe(true);

  await page.setViewportSize({ width: 1440, height: 960 });
  await page.getByRole("link", { name: "Return to findings" }).click();
  await expect(thread).toContainText("Assistant reply 4");
});
