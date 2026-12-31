// Investigations: a question about a published metric or dataset, answered with an agent a team keeps in Git. The server
// works out each preview itself, from repositories the suite writes. It has no chat model, so the browser is told of one
// and is sent an investigation as a server with a scripted model answered it (fixtures/investigation.json).
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page, type Route } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { AGENT, FILES, SKILL, commit, elsewhere, repository } from "./agentFiles";

const shots = process.env.SHOTS; // set to a directory to keep screenshots of each state
const developer = { "X-User": "j.doe", "X-Role": "developer" }, reviewer = { "X-User": "r.kim", "X-Role": "reviewer" };
const recorded = JSON.parse(readFileSync(fileURLToPath(new URL("./fixtures/investigation.json", import.meta.url)), "utf8"));
const METRIC = "metric:active_licenses", ASKING = "/#/investigations/new?about=" + encodeURIComponent(METRIC);
const QUESTION = recorded.question, OPENED = `/#/investigations/${recorded.id}`;
const CHANGED = "Since the preview, something it showed has changed: the team's files. Look at it again before you run it.";

async function post(request: APIRequestContext, headers: Record<string, string>, path: string, data: object) {
  const response = await request.post(path, { headers, data });
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}
/** Accept every proposal of a change set and publish it. */
async function publish(request: APIRequestContext, cs: string) {
  const { proposals } = await (await request.get(`/api/changesets/${cs}`, { headers: reviewer })).json();
  await post(request, reviewer, `/api/changesets/${cs}/accept`, { proposals: proposals.map((proposal: any) => proposal.id) });
  await post(request, reviewer, `/api/changesets/${cs}/publish`, { waiver: "Checked by the browser suite" });
}

// What is asked about, under the names the recorded investigation uses. Files that run later find the catalog without it.
test.beforeAll(async ({ request }) => {
  const { id: cs } = await post(request, developer, "/api/changesets", { title: "Licensing to ask about" });
  const domain = "producer_licensing", connection = "local";
  const edit = (kind: string, after: { name: string; [key: string]: unknown }) =>
    post(request, developer, "/api/edit", { kind, cs_id: cs, element_id: after.name, after });
  const field = (name: string, label: string, sql: string) => ({ name, label, expression: { sql } });
  await edit("domain", { name: domain, label: "Producer Licensing" });
  await edit("dataset", { name: "licenses", label: "Licenses", domain, connection, row_meaning: "One published license record", source: "PRODUCER_LICENSES",
    primary_key: ["license_id"], fields: [field("license_id", "License ID", "AGENT_AGENCY_LIC_ID_C"), field("status", "Status", "LIC_STATUS_C"),
      field("holder_key", "Holder", "PRODUCER_USERID_C")] });
  await edit("dataset", { name: "producers", label: "Producers", domain, connection, row_meaning: "One producer profile", source: "PRODUCER_KEY",
    primary_key: ["holder_key"], fields: [field("holder_key", "Holder", "PRODUCER_USERID_C")] });
  await edit("relationship", { name: "license_holder", label: "License held by producer", domain, from: "licenses", to: "producers",
    from_columns: ["holder_key"], to_columns: ["holder_key"], cardinality: "many_to_one", join_type: "left_outer" });
  await edit("metric", { name: "active_licenses", label: "Active licenses", domain, dataset: "licenses", datatype: "Integer",
    description: "License records whose status is Active.", expression: { sql: "COUNT(licenses.license_id) FILTER (WHERE licenses.status = '7010')" } });
  await publish(request, cs);
});
test.afterAll(async ({ request }) => {
  const { change_set_id: cs } = await post(request, developer, "/api/remove", { kind: "domain", element_id: "producer_licensing" });
  await publish(request, cs);
});

const main = (page: Page) => page.getByRole("main");
const button = (page: Page, name: string | RegExp) => main(page).getByRole("button", { name, exact: typeof name === "string" });
const question = (page: Page) => main(page).getByRole("textbox", { name: "Question", exact: true });

async function signIn(page: Page, name = "m.chen", role = "viewer") {
  await page.addInitScript(user => { localStorage.setItem("user", JSON.stringify(user)); localStorage.removeItem("local.csId"); }, { name, role });
}
/** The page at three widths: no accessibility rule broken, and nothing beyond the edge. */
async function readable(page: Page, name: string) {
  for (const width of [1440, 1000, 390]) {
    await page.setViewportSize({ width, height: 900 });
    if (shots) await page.screenshot({ path: `${shots}/${name}-${width}.png`, animations: "disabled", style: ".toasts { display: none }" });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}
async function sync(request: APIRequestContext, name = repository) {
  await post(request, developer, "/api/repositories/sync", { repository: name });
}

/** Say that the server has a chat model. The rest of each preview is what it worked out. */
async function withModel(page: Page, change: (plan: any) => object = plan => plan) {
  await page.route("**/api/investigations/preview", async route => {
    const response = await route.fetch(), plan = await response.json();
    if (!response.ok()) return route.fulfill({ response });
    await route.fulfill({ response, json: change({ ...plan, model: { id: "fake:chat", whose: "deployment" },
      blocking: plan.blocking.filter((stop: any) => stop.code !== "no_model") }) });
  });
}
type Answer = (route: Route) => unknown;
/** Answer each press of Run in turn, and return what was sent. */
async function answering(page: Page, ...answers: Answer[]) {
  const sent: any[] = [];
  await page.route(url => url.pathname === "/api/investigations", route => {
    if (route.request().method() !== "POST") return route.fallback();
    sent.push(route.request().postDataJSON());
    return answers.shift()!(route);
  });
  return sent;
}
const refused = (status: number, body: object): Answer => route => route.fulfill({ status, json: body });
const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const step = (id: number, state: string, label: string, extra: object = {}) =>
  frame("progress", { type: "step", id, state, label, depth: 0, ...extra });
const ran: Answer = route => route.fulfill({ headers: { "content-type": "text/event-stream" }, body: [
  step(1, "start", "Thinking"), step(1, "done", "Thinking", { duration_ms: 1500 }),
  step(2, "start", "Reading a definition", { detail: "Producers" }), step(2, "done", "Reading a definition", { duration_ms: 1 }),
  step(3, "start", "Thinking"), step(3, "done", "Thinking", { duration_ms: 1500 }), frame("result", recorded)].join("") });
/** One of the person's own investigations, as `now` says it stands at each look. */
async function kept(page: Page, now: () => object = () => recorded) {
  await page.route(`**/api/investigations/${recorded.id}`, route => route.request().method() === "GET" ? route.fulfill({ json: now() }) : route.fallback());
}

test.describe("with an agent of a repository the suite writes", () => {
  test.skip(elsewhere, "This server was started elsewhere and has no stand-in for GitHub.");
  test.beforeEach(async ({ request }) => {
    commit(FILES);
    await sync(request);
  });

  test("an analyst sees what a run would use, runs it, and follows what the answer cites", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    await signIn(page);
    await withModel(page);
    let end = () => {};
    const sent = await answering(page, route => new Promise<void>(resolve => { end = resolve; }).then(() => ran(route)));
    await kept(page);
    await page.goto("/#/metrics/active_licenses");
    await main(page).getByRole("link", { name: "Investigate" }).click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Investigate Active licenses");
    await expect(main(page)).toContainText("Application runtime · Copilot repository assets");

    // The only agent is picked already. What a run would use is there before anything is asked.
    await expect(main(page).getByRole("radio", { name: "Data Steward" })).toBeChecked();
    const plan = main(page).locator(".investigate-plan");
    await expect(plan).toContainText("Data Steward gets 3 files of data/agent-files and 2 definitions. It may read up to 3 more definitions, has 2 minutes, "
      + "and changes nothing. All of it goes to fake:chat, this deployment's chat model.");
    await expect(button(page, "Run")).toBeDisabled();
    await expect(main(page)).toContainText("Write a question first.");
    await main(page).getByText("explain-metric", { exact: true }).click();
    await expect(plan).toContainText("Data Steward with explain-metric gets 5 files");

    // The details name each file and why it is there, what was left out, and what the agent asked for and does not get.
    await button(page, "Review context").click();
    const files = plan.getByRole("table", { name: "Files the agent is given" }), row = (name: RegExp) => files.getByRole("row", { name });
    await expect(row(/steward\.agent\.md/)).toContainText("You picked it");
    await expect(row(/terms\.md/)).toContainText("copilot-instructions.md includes it");
    await expect(plan.getByRole("table", { name: "Files left out" })).toContainText("It applies to **/*.sql, and no file is named");
    await expect(plan.getByRole("table", { name: "Definitions of the run" }).getByRole("link")).toHaveText(["Active licenses", "Licenses"]);
    await expect(plan.getByRole("table", { name: "Tools asked for and given" }).getByRole("row", { name: /Bash/ })).toContainText("Nothing.");
    await expect(plan).toContainText("At most 3 reads of published definitions.");
    await expect(plan).toContainText("This app contacts none of them.");
    await expect(plan).not.toContainText("s3cret");
    await plan.getByLabel("Files the question is about").fill("reports/licenses.sql");
    await expect(row(/sql\.instructions\.md/)).toBeVisible();
    await readable(page, "investigate-context");

    // A path that cannot be one says so, and nothing can run until it is corrected.
    await question(page).fill(QUESTION);
    await expect(button(page, "Run")).toBeEnabled();
    await plan.getByLabel("Folder worked in").fill("/etc");
    await expect(plan.getByRole("alert")).toContainText("written from the top of the repository");
    await expect(button(page, "Run")).toBeDisabled();
    await plan.getByLabel("Folder worked in").fill("");
    await expect(button(page, "Run")).toBeEnabled();

    await button(page, "Run").click();
    await expect(button(page, "Stop")).toBeVisible();
    await expect(question(page)).toBeDisabled();
    await expect(main(page)).toContainText("You can leave this page. The answer is kept in your investigations.");
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ ref: METRIC, repository, agent: AGENT, skills: [SKILL], question: QUESTION, targets: ["reports/licenses.sql"] });
    end();

    // The answer has the address and the focus. Each statement links to what it cites, or says what the run did not have.
    await expect(page).toHaveURL(new RegExp(`#/investigations/${recorded.id}$`));
    await expect(page.locator(".investigation-head")).toBeFocused();
    const said = main(page).getByRole("region", { name: "Answer" }).getByRole("listitem");
    await expect(said).toHaveCount(5);
    await expect(said.nth(0).getByRole("link")).toHaveText(["Active licenses", "Licenses › Status"]);
    await expect(said.nth(0)).not.toContainText("Not verified");
    await expect(said.nth(2)).toContainText("The run did not have Lineage of Active licenses.");
    await expect(said.nth(3)).toContainText("The run did not have policy:7.");
    await expect(said.nth(3).getByRole("link")).toHaveCount(0);
    await expect(said.nth(4)).toContainText("It cites nothing.");
    await expect(main(page).getByRole("region", { name: "Still open" }).getByRole("listitem")).toHaveCount(3);
    await readable(page, "investigation-answer");
    await button(page, /^Thought for/).click();
    await expect(main(page)).toContainText("There is no published definition with this id.");
    await button(page, "What it used").click();
    await expect(main(page).getByRole("table", { name: "Definitions of the run" }).getByRole("row", { name: /^Producers/ })).toContainText("The agent read it");
    await expect(main(page).getByRole("link", { name: AGENT })).toHaveAttribute("href", `https://${repository}/blob/${recorded.repository.commit}/${AGENT}`);
    await expect(main(page)).toContainText("2 of at most 3");
    await readable(page, "investigation-used");

    // The form left no address behind, so Back is the metric.
    await page.goBack();
    await expect(page).toHaveURL(/#\/metrics\/active_licenses$/);
    expect(errors).toEqual([]);
  });

  test("an agent that can no longer be used says why, and nothing of what it would read", async ({ page, request }) => {
    await signIn(page);
    await withModel(page);
    await page.goto(`${ASKING}&repository=${encodeURIComponent(repository)}&agent=${encodeURIComponent(AGENT)}`);
    const plan = main(page).locator(".investigate-plan");
    await expect(plan).toContainText("It may read up to 3 more definitions");
    commit({ ...FILES, [AGENT]: "<!-- Licence: MIT -->\n" + FILES[AGENT] });
    await sync(request);
    await page.reload();
    await question(page).fill(QUESTION);
    await expect(plan).toContainText("cannot be used. It has no front matter: the very first line must be ---");
    await expect(plan).not.toContainText("more definition");
    await expect(button(page, "Run")).toBeDisabled();
    await button(page, "Review context").click();
    await expect(plan.getByText("What it may read")).toHaveCount(0);
    await expect(plan.getByRole("row", { name: new RegExp(AGENT) })).toHaveCount(0);
    await readable(page, "investigate-unusable-agent");
  });

  test("a run that was stopped, refused or lost keeps what was chosen and written", async ({ page }) => {
    await signIn(page);
    let look = () => {}, looks = 0, slow = false;
    await withModel(page, plan => ({ ...plan, fingerprint: `${plan.fingerprint}-${++looks}` }));
    const waits: Answer = () => new Promise(() => {}); // until the browser gives up on it
    const sent = await answering(page, waits, refused(409, { kind: "changed", detail: CHANGED, changed: ["the team's files"] }),
      refused(502, { detail: "The model provider could not complete this turn." }), ran);
    await kept(page);
    await page.goto(ASKING);
    await question(page).fill(QUESTION);
    await button(page, "Run").click();
    await button(page, "Stop").click();
    await expect(main(page)).toContainText("Stopped. What you chose and wrote is still here.");
    await expect(question(page)).toHaveValue(QUESTION);

    // Somebody synced since: the page says so, looks again, and offers no run before that is there.
    await page.route("**/api/investigations/preview", async route => {
      if (slow) await new Promise<void>(resolve => { look = resolve; });
      await route.fallback();
    });
    slow = true;
    await button(page, "Run").click();
    await expect(main(page)).toContainText(CHANGED);
    await expect(button(page, "Run")).toBeDisabled();
    await expect(main(page).getByRole("status").filter({ hasText: "Working it out…" })).toBeVisible();
    slow = false;
    look();
    await button(page, "Run").click();

    // One that failed can be sent again, as the same press. Asking something else is another one.
    await expect(main(page).getByRole("alert")).toContainText("could not complete this turn");
    await question(page).fill("Something else?");
    await expect(main(page).getByRole("alert")).toHaveCount(0);
    await question(page).fill(QUESTION);
    await button(page, "Run").click();
    await expect(page).toHaveURL(new RegExp(`#/investigations/${recorded.id}$`));
    expect(sent).toHaveLength(4);
    expect(new Set(sent.map(one => one.key)).size).toBe(4);
    expect(sent[2].fingerprint).not.toBe(sent[1].fingerprint);
  });

  test("a press that was lost on the way is sent again, and joins the run it had started", async ({ page }) => {
    await signIn(page);
    await withModel(page);
    const sent = await answering(page, route => route.abort(), refused(409, { kind: "running", detail: "This investigation is running.", id: recorded.id }));
    let status = "running";
    await kept(page, () => status === "running" ? { ...recorded, status, statements: [], open_points: [], reads: [], usage: null } : recorded);
    await page.goto(ASKING);
    await question(page).fill(QUESTION);
    await button(page, "Run").click();
    await button(page, "Retry").click();
    await expect(page).toHaveURL(new RegExp(`#/investigations/${recorded.id}$`));
    expect(sent[1]).toEqual(sent[0]);
    await expect(main(page)).toContainText("This is still running. The answer appears here when it has ended, in at most 2 minutes.");
    await expect(main(page).getByRole("link", { name: "Change and run again" })).toHaveCount(0);
    status = "ok";
    await expect(main(page).getByRole("region", { name: "Answer" })).toBeVisible({ timeout: 10_000 });

    // Asked again from here, the form starts with what was asked and picked then.
    await main(page).getByRole("link", { name: "Change and run again" }).click();
    await expect(question(page)).toHaveValue(QUESTION);
    await expect(main(page).getByRole("radio", { name: "Data Steward" })).toBeChecked();
    await expect(main(page).getByRole("checkbox", { name: "explain-metric" })).toBeChecked();
  });

  test("the whole form works from the keyboard", async ({ page }) => {
    commit({ ...FILES, ".github/agents/analyst.agent.md": "---\nname: Business analyst\ndescription: Answers in the words of the business.\ntools: []\n---\nBe brief.\n" });
    await sync(page.request);
    await signIn(page);
    await withModel(page);
    const sent = await answering(page, ran);
    await kept(page);
    await page.goto("/#/datasets/licenses");
    await main(page).getByRole("link", { name: "Investigate" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Investigate Licenses");
    await expect(main(page)).toContainText("Pick an agent first.");
    await question(page).focus();
    await page.keyboard.type("What is one row?");
    await page.keyboard.press("Tab");
    await page.keyboard.press("ArrowDown"); // the arrows move between the agents and pick
    await expect(main(page).getByRole("radio", { name: "Data Steward" })).toBeChecked();
    await page.keyboard.press("ArrowUp");
    await expect(main(page).getByRole("radio", { name: "Business analyst" })).toBeChecked();
    await expect(main(page).locator(".investigate-plan")).toContainText("Business analyst gets");
    await expect(main(page).locator(".investigate-plan")).toContainText("It reads no other definition, has 2 minutes, and changes nothing.");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Space");
    await expect(main(page).getByRole("checkbox", { name: "explain-metric" })).toBeChecked();
    await expect(button(page, "Run")).toBeEnabled();
    await page.keyboard.press("Tab");
    await expect(button(page, "Review context")).toBeFocused();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await expect(page.locator(".investigation-head")).toBeFocused();
    expect(sent[0]).toMatchObject({ ref: "dataset:licenses", agent: ".github/agents/analyst.agent.md", skills: [SKILL], question: "What is one row?" });
  });

  test("a developer previews a skill from Agent assets, and is told how to set up a chat model", async ({ page }) => {
    await signIn(page, "j.doe", "developer");
    await page.goto("/#/assets");
    await main(page).getByRole("link", { name: "explain-metric" }).click();
    await main(page).getByRole("link", { name: "Preview context" }).click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("New investigation");
    await main(page).getByRole("combobox", { name: "What is it about?" }).selectOption({ label: "Active licenses (metric)" });
    await expect(main(page).getByRole("checkbox", { name: "explain-metric" })).toBeChecked();
    // The server of this suite has no chat model, so this is what it says of itself.
    const plan = main(page).locator(".investigate-plan");
    await expect(plan).toContainText("This cannot run yet.");
    await expect(plan).toContainText("No chat model is set up, so nothing can run. Whoever runs this app names one in IHUB_CHAT_MODEL");
    await question(page).fill(QUESTION);
    await expect(button(page, "Run")).toBeDisabled();
    await readable(page, "investigate-no-model");
    await signIn(page, "m.chen", "viewer");
    await page.goto(ASKING);
    await page.reload();
    await expect(plan).toContainText("Ask whoever runs this app to set one up.");
    await expect(plan).not.toContainText("IHUB_CHAT_MODEL");
  });
});

test("many agents are searched, and what was picked stays", async ({ page }) => {
  await signIn(page);
  const of = (n: number, kind: string, name: string) => ({ repository: `github.example.com/data/${n % 2 ? "one" : "two"}`, path: `.github/${kind}/${n}.md`, name: `${name} ${n}`, description: `What ${name.toLowerCase()} ${n} is for.` });
  const agents = Array.from({ length: 30 }, (_, n) => ({ ...of(n, "agents", "Agent"), id: `agent-${n}` })), skills = Array.from({ length: 8 }, (_, n) => ({ ...of(1, "skills", "Skill"), name: `Skill ${n}`, path: `.github/skills/${n}/SKILL.md` }));
  await page.route("**/api/investigations/choices?*", route => {
    const query = new URL(route.request().url()).searchParams, q = query.get("q") || "";
    const found = agents.filter(agent => agent.name.includes(q) || !q), able = skills.filter(skill => skill.name.includes(q) || !q);
    return route.fulfill({ json: { ref: METRIC, label: "Active licenses", state: "ready", agents: q ? found : found.slice(0, 20), agents_total: found.length, skills: able, skills_total: able.length, model: { id: "fake:chat", whose: "deployment" }, runtime: recorded.runtime } });
  });
  await page.route("**/api/investigations/preview", route => route.fulfill({ status: 409, json: { detail: "The files of this repository have not been read yet." } }));
  await page.goto(ASKING);
  const picks = main(page).getByRole("group", { name: "Agent" });
  await expect(picks.getByRole("radio")).toHaveCount(20);
  await expect(picks).toContainText("The first 20 of 30. Search to find the others.");
  await expect(picks).toContainText("data/one");
  await readable(page, "investigate-many");
  await picks.getByRole("searchbox", { name: "Search agents" }).fill("Agent 27");
  await expect(picks.getByRole("radio")).toHaveCount(1);
  await picks.getByText("Agent 27", { exact: true }).click();
  await expect(main(page).locator(".investigate-plan").getByRole("alert")).toContainText("have not been read yet");
  await picks.getByRole("searchbox").fill("nothing like it");
  await expect(picks).toContainText("No agent matches “nothing like it”.");
  await expect(picks.getByRole("radio", { name: "Agent 27" })).toBeChecked();
  // Five skills at most. The others can be picked once one of those is given up.
  const able = main(page).getByRole("group", { name: /^Skills/ });
  for (const n of [0, 1, 2, 3, 4]) await able.getByText(`Skill ${n}`, { exact: true }).click();
  await expect(able.getByRole("checkbox", { name: "Skill 5" })).toBeDisabled();
  await able.getByText("Skill 0", { exact: true }).click();
  await expect(able.getByRole("checkbox", { name: "Skill 5" })).toBeEnabled();
});

test("where there is nothing to answer with, each role is told what it can do", async ({ page }) => {
  let state = "empty";
  await page.route("**/api/investigations/choices?*", route => route.fulfill({ json: { ref: METRIC, label: "Active licenses", state, agents: [],
    agents_total: 0, skills: [], skills_total: 0, model: { id: null, whose: "deployment" }, runtime: recorded.runtime } }));
  await page.goto("/");
  for (const [name, role, says] of [
    ["m.chen", "viewer", { empty: "Ask a developer to sync your team's repository.", off: "Ask a developer to set them up.",
      broken: "A developer has to correct it", ready: "The repositories open to you hold none." }],
    ["j.doe", "developer", { empty: "Sync a repository under Agent assets.", off: "Agent assets shows how.",
      broken: "Nothing from Git is used until it is corrected.", ready: "Agent assets says why for each file." }]] as const) {
    await page.evaluate(user => localStorage.setItem("user", JSON.stringify(user)), { name, role });
    for (state of Object.keys(says)) {
      await page.goto(ASKING);
      await page.reload();
      await expect(main(page)).toContainText(says[state as keyof typeof says]);
      await expect(main(page).getByRole("link", { name: "Open Agent assets" })).toHaveCount(role === "developer" ? 1 : 0);
      await expect(button(page, "Run")).toHaveCount(0);
    }
  }
  await readable(page, "investigate-nothing");
});

test("nothing leads to investigations where no repositories are set up", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/status", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), repositories: false } });
  });
  await page.goto("/#/metrics/active_licenses");
  await expect(main(page).getByRole("heading", { name: /^Active licenses/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Investigat/ })).toHaveCount(0);
});

test("an open point goes to its owner, whose answer shows on the investigation", async ({ page }) => {
  await signIn(page);
  let asked: object | null = null;
  await kept(page, () => ({ ...recorded, open_points: recorded.open_points.map((point: any, i: number) => i ? point : { ...point, question: asked }) }));
  const sent: any[] = [];
  await page.route(`**/api/investigations/${recorded.id}/questions`, route => {
    sent.push(route.request().postDataJSON());
    asked = { id: "Q-1", status: "open", answer: null };
    return route.fulfill({ json: { ...asked, created: true } });
  });
  await page.goto(OPENED);
  const open = main(page).getByRole("region", { name: "Still open" }).getByRole("listitem");
  await expect(open.nth(0)).toContainText("Found by the app");
  await expect(open.nth(1).getByRole("button", { name: "Ask the developer" })).toBeVisible();
  await expect(open.nth(2)).toContainText("The agent says this is open");
  await open.nth(0).getByRole("button", { name: "Ask the business owner" }).click();
  const dialog = page.getByRole("dialog", { name: "Ask the business owner" });
  await expect(dialog).toContainText("with your name and what you were asking: Code S appears in the data");
  await dialog.getByLabel("Anything to add (optional)").fill("Needed for the yearly report.");
  await dialog.getByRole("button", { name: "Send" }).click();
  await expect(open.nth(0)).toContainText("Asked, no answer yet");
  expect(sent).toEqual([{ point: 0, note: "Needed for the yearly report." }]);
  asked = { id: "Q-1", status: "answered", answer: "S is a suspended license. It does not count." };
  await page.reload();
  await expect(open.nth(0)).toContainText("S is a suspended license. It does not count.");
  await expect(open.nth(0).getByRole("button")).toHaveCount(0);
});

test("an investigation says what became of it and of what it used", async ({ page }) => {
  await signIn(page);
  let now: any = { ...recorded, evidence: recorded.evidence.map((one: any, i: number) => ({ ...one, now: ["changed", "gone"][i] || "same" })) };
  await kept(page, () => now);
  await page.goto(OPENED);
  await expect(main(page).getByRole("note")).toContainText("Since this was answered, Active licenses has changed, Licenses is no longer published.");
  for (const [change, says] of [
    [{ status: "unanswered", reason: "The chat model did not answer the question.", statements: [] }, "The chat model did not answer the question."],
    [{ status: "limit", reason: "The run reached its time limit.", statements: [] }, "The run reached its time limit."],
    [{ status: "interrupted", reason: "", statements: [] }, "The server stopped before this run ended, so there is no answer."],
    [{ tools: [], reads: [], limits: { ...recorded.limits, reads: 0 } }, "Context only"]] as const) {
    now = { ...recorded, ...change };
    await page.reload();
    await expect(main(page)).toContainText(says);
    // What the app found open is there however a run ended.
    await expect(main(page).getByRole("region", { name: "Still open" })).toBeVisible();
  }
  const { id, ref, label, asked_at } = recorded;
  now = { id, ref, label, question: QUESTION, status: "ok", asked_at, withheld: "The repository this investigation used is no longer open to you, so what it used and answered is not shown." };
  await page.reload();
  await expect(main(page)).toContainText("no longer open to you");
  await expect(main(page)).toContainText(QUESTION);
  await expect(main(page)).not.toContainText("Data Steward");
  await readable(page, "investigation-withheld");
});

test("a person finds, narrows and deletes their own investigations", async ({ page }) => {
  await signIn(page);
  const row = (n: number, more: object = {}) => ({ id: `RUN-${n}`, ref: METRIC, label: "Active licenses", question: `Question ${n}?`, status: "ok",
    asked_at: recorded.asked_at, agent: "Data Steward", repository, ...more });
  let rows = [row(1, { id: recorded.id, question: QUESTION }), row(2, { ref: "dataset:licenses", label: "Licenses", status: "error" }),
    row(3, { agent: undefined, repository: undefined, withheld: "Closed." })];
  await page.route(url => url.pathname === "/api/investigations", route => {
    const query = new URL(route.request().url()).searchParams;
    const items = rows.filter(one => one.question.includes(query.get("q") || "") && (!query.get("ref") || one.ref === query.get("ref")));
    return route.fulfill({ json: { items, next: null, total: items.length } });
  });
  await kept(page);
  await page.goto("/");
  await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Investigations" }).click();
  const list = main(page).getByRole("table", { name: "Your investigations" });
  await expect(list.getByRole("row")).toHaveCount(4);
  await expect(list.getByRole("row", { name: /^Question 2/ })).toContainText("Failed");
  await expect(list.getByRole("row", { name: /^Question 3/ })).toContainText("Its repository is no longer open to you");
  await expect(main(page)).toContainText("Your own. One is kept for 30 days. Developers and reviewers can open the record of each run.");
  await readable(page, "investigations-list");
  await main(page).getByRole("searchbox", { name: "Search your investigations" }).fill("Question 2");
  await expect(list.getByRole("row")).toHaveCount(2);
  await expect(page).toHaveURL(/#\/investigations\?q=Question(\+|%20)2$/);
  await page.goto("/#/investigations?about=dataset%3Alicenses");
  await expect(main(page)).toContainText("Only those about Licenses.");
  await main(page).getByRole("link", { name: "Show all" }).click();

  await list.getByRole("link", { name: QUESTION }).click();
  await page.route(`**/api/investigations/${recorded.id}`, route => {
    if (route.request().method() !== "DELETE") return route.fallback();
    rows = rows.slice(1);
    return route.fulfill({ json: { deleted: recorded.id } });
  });
  await button(page, "Investigation actions").click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page.getByRole("dialog", { name: "Delete this investigation?" }).getByRole("button", { name: "Delete" }).click();
  await expect(page).toHaveURL(/#\/investigations$/);
  await expect(list.getByRole("row")).toHaveCount(3);
  rows = [];
  await page.reload();
  await expect(main(page)).toContainText("Nothing asked yet");
});

test("somebody else's investigation is not there", async ({ page }) => {
  await signIn(page);
  await page.goto("/#/investigations/RUN-of-somebody-else");
  await expect(main(page)).toContainText("This investigation is not here");
  await readable(page, "investigation-missing");
});
