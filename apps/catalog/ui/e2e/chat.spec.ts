import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";

const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const answer = (question: string, rows: unknown[][], extra: object = {}) => ({
  question, planner: "rules", model_version: 1, notes: [], overrides: [], steps: [{ kind: "start", text: "Start from Licenses" }],
  routing: { decision: "catalog", chosen: null, reason: "No approved question matched" }, grain: "one license",
  sql: "SELECT 1", params: [], columns: [{ key: "n", label: "Licenses" }], rows, row_count: rows.length, truncated: false, ...extra,
});
const reply = (text: string) => ({ reply: text, context_sections: [], tool_log: [], proposals: [], questions: [] });

const developer = { "X-User": "j.doe", "X-Role": "developer" };
async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function openAsk(page: Page, path = "ask") {
  await page.goto("/#/" + path);
  const bar = page.locator("form.question-bar");
  const box = bar.getByLabel("Business question");
  await expect(box).toBeVisible();
  return { bar, box, turns: page.locator(".chat-turn.assistant"), results: page.getByRole("heading", { name: /^Result:/ }),
    // An empty chat greets with the domain's name, or plainly where the catalog has no domain yet.
    greeting: page.getByRole("heading", { name: /^Ask (about .+|a business question)$/ }),
    rail: page.getByRole("navigation", { name: "Conversations" }) };
}

async function openAssistant(page: Page) {
  await page.goto("/#/home");
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  return { panel, box: panel.getByRole("textbox", { name: "Message to assistant" }),
    log: panel.getByRole("log", { name: "Assistant conversation" }) };
}

test("Assistant and Inspector share a resizable panel that remembers the preferred width", async ({ page }) => {
  const { panel, box } = await openAssistant(page);
  const divider = panel.getByRole("separator", { name: "Resize side panel" });
  const toggle = page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true });
  const drag = async (dx: number) => {
    const { x, y, width, height } = (await divider.boundingBox())!;
    await page.mouse.move(x + width / 2, y + height / 2);
    await page.mouse.down();
    await page.mouse.move(x + width / 2 + dx, y + height / 2, { steps: 5 });
    await page.mouse.up();
  };
  await expect(panel).toHaveCSS("width", "380px");
  await box.fill("Unsent text");
  await drag(-160);
  await expect(panel).toHaveCSS("width", "540px");
  await expect(divider).toHaveAttribute("aria-valuenow", "540");
  await panel.getByRole("button", { name: "Inspector" }).click();
  await expect(panel).toHaveCSS("width", "540px");
  await panel.getByRole("button", { name: "Close side panel" }).click();
  await toggle.click();
  await expect(panel).toHaveCSS("width", "540px");
  await expect(box).toHaveValue("Unsent text");

  // The main area keeps 600px on desktop. The overlay on smaller screens needs no such reserve.
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect(page.getByRole("main")).toHaveCSS("width", "600px");
  // The sidebar frees space for the saved width without closing the chat or changing its draft.
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(panel).toHaveCSS("width", "540px");
  await expect(page.getByRole("main")).toHaveCSS("width", "684px");
  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect(panel).toHaveCSS("width", "464px");
  await expect(box).toHaveValue("Unsent text");
  await page.setViewportSize({ width: 1024, height: 900 });
  await expect(panel).toHaveCSS("width", "540px");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(divider).toBeHidden();
  await expect(panel).toHaveCSS("width", "380px");
  expect(await panel.evaluate(el => el.getBoundingClientRect().left >= 0 && el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.setViewportSize({ width: 360, height: 840 });
  await expect(panel).toHaveCSS("width", "360px");
  await page.setViewportSize({ width: 1680, height: 960 });
  await page.reload();
  await toggle.click();
  await expect(panel).toHaveCSS("width", "540px");
  await drag(-300);
  await expect(panel).toHaveCSS("width", "760px");
  await drag(500);
  await expect(panel).toHaveCSS("width", "320px");
  await divider.dblclick();
  await expect(panel).toHaveCSS("width", "380px");
  await divider.press("ArrowLeft");
  await expect(panel).toHaveCSS("width", "396px");
  await divider.press("ArrowRight");
  await expect(panel).toHaveCSS("width", "380px");
  await divider.press("End");
  await expect(panel).toHaveCSS("width", "760px");
  await divider.press("Enter");
  await expect(panel).toHaveCSS("width", "380px");
  await divider.press("Escape");
  await expect(panel).toBeHidden();
  await expect(toggle).toBeFocused();
});

test("Ask keeps each question and answer, and refines an answer where it stands", async ({ page }) => {
  const asked: any[] = [];
  await page.route("**/api/ask", async route => {
    const body = route.request().postDataJSON();
    asked.push(body);
    if (body.question === "second" && !body.route) return route.fulfill({ json: {
      question: "second", error: "Close to an approved question", routing: null,
      suggestions: [{ name: "approved", question: "An approved wording", label: "Approved", why: "Shares 2 terms", inputs: [] }],
    } });
    // The server says what it showed the planner of the conversation; the third answer is a follow-up.
    await route.fulfill({ json: answer(body.question, [[asked.length]], body.question === "third"
      ? { conversation: { sent: 2, shortened: 0, omitted: 0, tokens: 40, used: true, stored: true } } : {}) });
  });
  // The address the page had before it was called Ask still opens it.
  const { bar, box, turns, results, greeting, rail } = await openAsk(page, "verify");
  await expect(page).toHaveURL(/#\/ask$/);
  await expect(greeting).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "New chat" })).toBeVisible();
  await expect(box).toHaveAttribute("placeholder", "Ask a business question…");

  // Enter sends; Shift+Enter starts a new line and the box clears once the question is asked.
  await box.fill("first");
  await box.press("Shift+Enter");
  await expect(box).toHaveValue("first\n");
  await box.press("Enter");
  await expect(results).toHaveCount(1);
  await expect(box).toHaveValue("");
  await expect(greeting).toHaveCount(0);
  // From its first question on, the conversation is called by it, leads the list and is named in the address.
  await expect(page.getByRole("heading", { level: 1, name: "first", exact: true })).toBeVisible();
  await expect(rail.getByRole("list", { name: "Today" }).getByRole("link")).toHaveText(["first"]);
  await expect(rail.getByRole("link", { name: "first" })).toHaveAttribute("aria-current", "page");
  await expect(page).toHaveURL(new RegExp("#/ask/" + asked[0].session + "$"));
  await expect(box).toHaveAttribute("placeholder", "Ask a follow-up…");
  await box.fill("second");
  await bar.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByRole("region", { name: "Did you mean…" })).toBeVisible();
  await box.fill("third");
  await box.press("Enter");
  await expect(results).toHaveCount(2);
  await expect(turns).toHaveCount(3);
  // The server keeps the conversation: each question goes alone, with the conversation's id and its own turn id.
  expect(asked.map(body => body.question)).toEqual(["first", "second", "third"]);
  expect(asked.every(body => !("messages" in body) && !("history" in body))).toBe(true);
  expect(new Set(asked.map(body => body.session)).size).toBe(1);
  expect(new Set(asked.map(body => body.turn)).size).toBe(3);
  await expect(turns.nth(2)).toContainText("Follow-up: planned from this question and 2 earlier turns of the conversation.");

  // Declining the suggestions answers the second question in its own turn.
  await turns.nth(1).getByRole("button", { name: "None of these, answer from the catalog" }).click();
  await expect(turns.nth(1).getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await expect(turns).toHaveCount(3);
  // A refinement asks the same turn again, so the server replaces it and reads only the turns before it.
  expect(asked.at(-1)).toMatchObject({ question: "second", route: "catalog", turn: asked[1].turn });

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 960 });

  // A test asks one question alone: a follow-up cannot be saved, and a saved answer names its turn for the server to check.
  const saved: any[] = [];
  await page.route("**/api/examples", async route => {
    if (route.request().method() !== "POST") return route.fallback();
    saved.push(route.request().postDataJSON());
    await route.fulfill({ status: 400, json: { detail: "Not saved in this check" } });
  });
  const save = { name: "Looks right — save as a test" };
  await expect(turns.nth(2).getByRole("button", save)).toBeDisabled();
  await turns.nth(0).getByRole("button", save).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).toMatchObject({ question: "first", session: asked[0].session, turn: asked[0].turn });

  // A new chat is a new conversation at an address that names none, and the box is ready for its first question.
  await rail.getByRole("button", { name: "New chat" }).click();
  await expect(turns).toHaveCount(0);
  await expect(greeting).toBeVisible();
  await expect(page).toHaveURL(/#\/ask$/);
  await expect(box).toBeFocused();
  await box.fill("fourth");
  await box.press("Enter");
  await expect(results).toHaveCount(1);
  expect(asked.at(-1).session).not.toBe(asked[0].session);
});

test("Ask stops a question that is still running and can ask it again", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/ask", async route => {
    if (++calls === 1) return; // never answered: the page aborts it
    await route.fulfill({ json: answer("slow", [[7]]) });
  });
  const { bar, box, turns } = await openAsk(page);
  await box.fill("slow");
  await box.press("Enter");
  // What was written while it ran is not sent by stopping it.
  await expect(bar.getByRole("button", { name: "Stop", exact: true })).toBeVisible();
  await box.fill("the next question");
  await bar.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(turns.last()).toContainText("Stopped.");
  await expect(bar.getByRole("button", { name: "Ask" })).toBeEnabled();
  await expect(box).toHaveValue("the next question");
  await expect(turns).toHaveCount(1);
  expect(calls).toBe(1);
  await turns.last().getByRole("button", { name: "Retry" }).click();
  await expect(turns.last().getByRole("heading", { name: /^Result:/ })).toBeVisible();
  await expect(turns).toHaveCount(1);
});

test("Ask shows the answer before its summary, and asks a suggested question next", async ({ page }) => {
  const asked: any[] = [];
  const summary = {
    status: "ok", text: "Seven licenses are on file, all of them active.", highlights: ["7 licenses in all"],
    context: ["A license is one published license record."], follow_ups: ["How many licenses are there by state?"],
    basis: { rows: 1, complete: false, total_rows: 1234 }, queries: 1,
  };
  await page.route("**/api/ask", async route => {
    const body = route.request().postDataJSON();
    asked.push(body);
    // The answer goes first with its rows; the result that completes it carries the summary and not the rows again.
    const { rows, ...rest } = { ...answer(body.question, [[7]]), run_id: `RUN-${asked.length}` };
    // The second stream ends after the answer: the connection was lost while the summary was being written.
    await route.fulfill({ headers: { "content-type": "text/event-stream" },
      body: frame("partial", { ...rest, rows, summary: { status: "pending" } }) + (asked.length === 1 ? frame("result", { ...rest, summary }) : "") });
  });
  const { box, turns, results } = await openAsk(page);
  await box.fill("How many licenses are there?");
  await box.press("Enter");
  const written = turns.nth(0).getByRole("region", { name: "Summary" });
  await expect(written).toContainText("Seven licenses are on file, all of them active.");
  await expect(written.getByRole("listitem")).toHaveText(["7 licenses in all", "A license is one published license record."]);
  await expect(written).toContainText("It describes the first 1 of 1,234 rows. Written by the model from figures of this result.");
  // The rows came with the answer and are still there once the summary has arrived.
  await expect(turns.nth(0).getByRole("table", { name: "Result" })).toContainText("7");
  expect(asked[0].summary).toBe(true);
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);

  await written.getByRole("button", { name: "How many licenses are there by state?" }).click();
  await expect(results).toHaveCount(2);
  expect(asked[1]).toMatchObject({ question: "How many licenses are there by state?", session: asked[0].session });
  expect(asked[1].turn).not.toBe(asked[0].turn);
  // A summary that never arrives leaves the answer in place and says so, with nothing to retry.
  await expect(turns.nth(1).getByRole("region", { name: "Summary, answer 2" })).toContainText("No summary was written.");
  await expect(turns.nth(1).getByRole("table", { name: "Result, answer 2" })).toContainText("7");
  await expect(turns.nth(1).getByRole("button", { name: "Retry" })).toHaveCount(0);
  await expect(page.locator("form.question-bar").getByRole("button", { name: "Ask" })).toBeVisible();
});

test("Ask offers Jump to latest after the reader scrolls up", async ({ page }) => {
  const rows = Array.from({ length: 60 }, (_, i) => [i]);
  await page.route("**/api/ask", route => route.fulfill({ json: answer(route.request().postDataJSON().question, rows) }));
  const { box, results } = await openAsk(page);
  for (const [i, question] of ["one", "two"].entries()) {
    await box.fill(question);
    await box.press("Enter");
    await expect(results).toHaveCount(i + 1);
  }
  const thread = page.getByRole("region", { name: "Conversation" });
  const jump = page.getByRole("button", { name: "Jump to latest" });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await thread.evaluate(el => { el.scrollTop = 0; });
    await expect(jump).toBeVisible();
    const button = (await jump.boundingBox())!;
    const column = (await thread.locator(".chat-column").boundingBox())!;
    const scroll = (await thread.boundingBox())!;
    expect(button.x >= column.x + column.width || button.y >= scroll.y + scroll.height).toBeTruthy();
  }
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
  // The server keeps the conversation: the new message goes alone with its turn id, and Retry sends the same turn.
  expect(sent).toHaveLength(2);
  expect(sent[1]).toEqual(sent[0]);
  expect(sent[0].messages).toEqual([{ role: "user", content: "What should I check?\n" }]);
  expect(sent[0]).toMatchObject({ turn: "1", session: expect.any(String) });

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).include("#catalog-side-panel").analyze()).violations).toEqual([]);
    expect(await page.locator("body").evaluate(body => body.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 960 });
  await panel.getByRole("button", { name: "New conversation" }).click();
  await expect(log.locator(".chat-turn")).toHaveCount(0);
});

test("Ask lists a person's conversations, opens one again with its answers, and deletes one", async ({ page, request }) => {
  test.setTimeout(120_000);
  const domain = "ask_history";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Ask history" } }));
  for (const [id, label] of [[domain, "Ask history"], ["ask_elsewhere", "Ask elsewhere"]])
    await json(await request.post("/api/edit", { headers: developer,
      data: { kind: "domain", cs_id: cs, element_id: id, after: { name: id, label } } }));
  await json(await request.post("/api/technical/publish", { headers: developer, data: { table: "PRODUCER_LICENSES", cs_id: cs, domain } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const sent: any[] = [];
  page.on("request", made => { if (made.url().endsWith("/api/ask")) sent.push(made.postDataJSON()); });
  const mine = async () => json(await request.get("/api/conversations", { headers: developer, params: { domain } }));
  // Its questions are worded for this test alone: the run checks find a run by the words of its question.
  const listed = "show all licenses";
  const weather = "What will the weather be in Lisbon?";

  const { box, turns, results, greeting, rail } = await openAsk(page);
  const links = rail.getByRole("link");
  await expect(greeting).toHaveText("Ask about Ask history");
  await expect(rail).toContainText("The questions you ask are kept here");
  await page.getByLabel("Planner").selectOption("rules");
  await box.fill(listed);
  await box.press("Enter");
  await expect(results).toHaveCount(1);
  const table = page.getByRole("table", { name: "Result", exact: true });
  const shown = await table.locator("tbody tr").allInnerTexts();
  expect(shown.length).toBeGreaterThan(0);
  const first = sent[0].session;
  await expect(page).toHaveURL(new RegExp("#/ask/" + first + "$"));
  await box.fill(weather);
  await box.press("Enter");
  await expect(turns.nth(1).getByRole("alert")).toContainText("Nothing in the question matches the Ask history catalog.");

  // A reload opens the conversation the address names: the answer comes back from its run with the rows it
  // had, dated, and the question that had no answer says why. Neither turn is asked again to show it.
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: listed })).toBeVisible();
  await expect(turns).toHaveCount(2);
  await expect(turns.nth(0)).toContainText(/Answered .+, and shown as it was then\./);
  expect(await table.locator("tbody tr").allInnerTexts()).toEqual(shown);
  await expect(turns.nth(0)).toContainText("draft " + cs);
  await expect(turns.nth(1)).toContainText("Not answered: Nothing in the question matches the Ask history catalog.");
  await expect(turns.nth(1).getByRole("alert")).toHaveCount(0);
  await expect(links).toHaveText([listed]);
  await expect(links.first()).toHaveAttribute("aria-current", "page");
  expect(sent).toHaveLength(2);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 960 });
  // A follow-up joins the same conversation at once: the server reads it with the turns it kept.
  await box.fill(listed);
  await box.press("Enter");
  await expect(results).toHaveCount(2);
  expect(sent[2].session).toBe(first);
  await expect(turns.nth(2)).toContainText("Earlier turns of the conversation were not used");
  // An answer read back is asked again in place, as the same turn.
  await turns.nth(0).getByRole("button", { name: "Ask again" }).click();
  await expect(turns.nth(0)).not.toContainText("shown as it was then");
  await expect(turns).toHaveCount(3);
  expect(sent[3]).toMatchObject({ session: first, turn: sent[0].turn, question: listed });

  // A second conversation leads the list. Each is opened by its link, and Back returns to the one before.
  await rail.getByRole("button", { name: "New chat" }).click();
  await expect(greeting).toBeVisible();
  await box.fill(weather);
  await box.press("Enter");
  await expect(turns.getByRole("alert")).toContainText("Nothing in the question matches");
  const second = sent[4].session;
  expect(second).not.toBe(first);
  await expect(links).toHaveText([weather, listed]);
  await links.nth(1).click();
  await expect(page).toHaveURL(new RegExp("#/ask/" + first + "$"));
  await expect(turns).toHaveCount(3);
  await expect(results).toHaveCount(2);
  await page.goBack();
  await expect(page).toHaveURL(new RegExp("#/ask/" + second + "$"));
  await expect(turns).toHaveCount(1);
  await expect(page.getByRole("heading", { level: 1, name: weather })).toBeVisible();

  // The header opens Home when another domain is chosen, as it does from every page. That domain has
  // conversations of its own, and a chat there starts empty.
  const domains = page.getByRole("combobox", { name: "Domain", exact: true });
  await domains.selectOption("ask_elsewhere");
  await expect(page).toHaveURL(/#\/home$/);
  await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Ask", exact: true }).click();
  await expect(page).toHaveURL(/#\/ask$/);
  await expect(greeting).toHaveText("Ask about Ask elsewhere");
  await expect(links).toHaveCount(0);
  await expect(rail).toContainText("The questions you ask are kept here");
  // A conversation opened by its address is read where it was asked: the header follows it to its domain.
  await page.goto("/#/ask/" + first);
  await expect(turns).toHaveCount(3);
  await expect(domains).toHaveValue(domain);
  await expect(links).toHaveText([weather, listed]);
  await expect(links.nth(1)).toHaveAttribute("aria-current", "page");

  // The search reads every question of a conversation, not only the one it is called by.
  const search = rail.getByRole("searchbox", { name: "Search conversations" });
  await search.fill("LISBON");
  await expect(links).toHaveText([weather, listed]);
  await search.fill("all lic");
  await expect(links).toHaveText([listed]);
  await search.fill("no such words");
  await expect(rail).toContainText("No conversation has a question with this text.");
  await search.fill("");
  await expect(links).toHaveCount(2);

  // Everyone has their own: another persona starts a new chat with a list of their own, and cannot open this one.
  const persona = page.getByRole("combobox", { name: "Persona", exact: true });
  await persona.selectOption("m.chen");
  await expect(page).toHaveURL(/#\/ask$/);
  await expect(links).toHaveCount(0);
  await page.goto("/#/ask/" + first);
  await expect(page.getByRole("main")).toContainText("This conversation is not here");
  await page.getByRole("button", { name: "Start a new chat" }).click();
  await expect(page).toHaveURL(/#\/ask$/);
  await persona.selectOption("j.doe");
  await expect(links).toHaveCount(2);

  // A conversation's menu deletes it after asking. The keyboard opens the menu, and Escape closes only the menu.
  const actions = rail.getByRole("button", { name: `Actions for “${listed}”` });
  await actions.focus();
  await page.keyboard.press("Enter");
  const menu = page.getByRole("menu", { name: `Actions for “${listed}”` });
  await expect(menu.getByRole("menuitem", { name: "Delete" })).toBeFocused();
  expect((await new AxeBuilder({ page }).include(".menu").analyze()).violations).toEqual([]);
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(actions).toBeFocused();
  await actions.click();
  await menu.getByRole("menuitem", { name: "Delete" }).click();
  const confirm = page.getByRole("dialog", { name: "Delete this conversation?" });
  await expect(confirm).toContainText(`“${listed}” and its questions are deleted.`);
  await confirm.getByRole("button", { name: "Cancel" }).click();
  expect((await mine()).total).toBe(2);
  await actions.click();
  await menu.getByRole("menuitem", { name: "Delete" }).click();
  await confirm.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(links).toHaveText([weather]);
  expect((await mine()).items.map((item: { id: string }) => item.id)).toEqual([second]);
  // Deleting the one that is open leaves a new chat.
  await links.first().click();
  await expect(turns).toHaveCount(1);
  await page.getByRole("button", { name: "Conversation actions" }).click();
  await page.getByRole("menuitem", { name: "Delete conversation" }).click();
  await confirm.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL(/#\/ask$/);
  await expect(greeting).toBeVisible();
  await expect(links).toHaveCount(0);
  expect((await mine()).total).toBe(0);
  expect(errors).toEqual([]);
});

test("Ask shows what a conversation keeps of a turn while its answer is not on the page", async ({ page }) => {
  // The server keeps a turn's question, plan and outcome, and an answer is read from its run. This conversation
  // is long, and its turns stand in every state a run can be found in.
  const noon = (daysAgo: number) => { const day = new Date(); day.setDate(day.getDate() - daysAgo); day.setHours(12, 0, 0, 0); return day.toISOString(); };
  const kept = (seq: number, more: object = {}) => ({ key: "t" + seq, seq, asked_at: noon(1), domain: null, question: "Question " + seq,
    status: "ok", outcome: "ok", row_count: 1204, plan: "rows of licenses; counted by state", continued: false, said: null, ...more });
  const all = Array.from({ length: 24 }, (_, index) => kept(index + 1));
  all[20] = kept(21, { status: "pending", outcome: null, row_count: null, plan: null });
  all[19] = kept(20, { status: "unanswered", outcome: "suggestions", row_count: null, plan: null, said: "Close to an approved question" });
  const states: Record<string, string> = { t22: "off", t23: "pruned", t19: "running" };
  const read: string[] = [];
  await page.route(/\/api\/conversations(\?.*)?$/, route => route.fulfill({ json: { next: null, total: 4, items: [
    { id: "kept", title: "Question 1", started_at: noon(1), updated_at: noon(0) },
    { id: "y", title: "Asked yesterday", started_at: noon(1), updated_at: noon(1) },
    { id: "w", title: "Asked this week", started_at: noon(3), updated_at: noon(3) },
    { id: "o", title: "Asked " + "long ago ".repeat(30), started_at: noon(40), updated_at: noon(40) },
  ] } }));
  await page.route(/\/api\/conversations\/kept(\?.*)?$/, route => {
    const before = Number(new URL(route.request().url()).searchParams.get("before"));
    const turns = before ? all.filter(turn => turn.seq < before) : all.slice(-20);
    return route.fulfill({ json: { id: "kept", title: "Question 1", started_at: noon(1), updated_at: noon(0), total: all.length, turns } });
  });
  await page.route(/\/api\/conversations\/kept\/turns\/[^/]+$/, route => {
    const key = route.request().url().split("/").pop()!;
    read.push(key);
    const turn = all.find(one => one.key === key)!;
    const state = states[key] || "recorded";
    if (state === "running") states[key] = "recorded"; // answered by the time it is checked again
    return route.fulfill({ json: state !== "recorded" ? { turn, state } : { turn, state, answered_at: noon(1),
      asked: { question: turn.question, target: "published", cs_id: null, parameters: {}, dimension: null, overrides: [], verified_query: null, route: "auto" },
      answer: { ...answer(turn.question, [[7], [8]], { row_count: 1204, rows_kept: 2, run_id: "RUN-" + key }) } } });
  });
  const asked: any[] = [];
  await page.route("**/api/ask", route => {
    asked.push(route.request().postDataJSON());
    return route.fulfill({ json: answer(asked.at(-1).question, [[9]]) });
  });

  const { turns, results, rail } = await openAsk(page, "ask/kept");
  await expect(turns).toHaveCount(20);
  // The list is in the order it was added to, under the day of each conversation's last question.
  for (const [day, names] of [["Today", ["Question 1"]], ["Yesterday", ["Asked yesterday"]], ["Previous 7 days", ["Asked this week"]],
    ["Older", [/^Asked long ago/]]] as const)
    await expect(rail.getByRole("list", { name: day }).getByRole("link")).toHaveText([...names]);
  await expect(rail).toContainText(/A conversation is kept for \d+ days after its last question\./);
  // The latest three turns read their answers by themselves. Here two of them have none to read.
  await expect(turns.nth(19)).toContainText("Answered ");
  await expect(turns.nth(19)).toContainText("Its record kept the first 2 of 1,204 rows.");
  await expect(turns.nth(18)).toContainText("It returned 1,204 rows.");
  await expect(turns.nth(18)).toContainText("The record of this answer is older than records are kept for");
  await expect(turns.nth(17)).toContainText("This deployment keeps no record of what an answer returned");
  expect(read.sort()).toEqual(["t22", "t23", "t24"]);
  await expect(turns.nth(16)).toContainText("This question was stopped, or failed, before it was answered.");
  await expect(turns.nth(15)).toContainText("Approved questions close to this one were offered, and none was chosen.");
  // An earlier turn shows its outcome and its plan in words until its answer is asked for.
  const earlier = turns.nth(13);
  await expect(earlier).toContainText("It returned 1,204 rows.");
  await expect(earlier).toContainText("Planned as rows of licenses; counted by state.");
  await expect(results).toHaveCount(1);
  await earlier.getByRole("button", { name: "Show the answer" }).click();
  await expect(earlier.getByRole("heading", { name: /^Result:/ })).toBeVisible();
  // One that is still being answered is checked again.
  await turns.nth(14).getByRole("button", { name: "Show the answer" }).click();
  await expect(turns.nth(14)).toContainText("This question is being answered now.");
  await turns.nth(14).getByRole("button", { name: "Check again" }).click();
  await expect(turns.nth(14).getByRole("heading", { name: /^Result:/ })).toBeVisible();
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);

  // Turns before the ones shown are read a page at a time, and the reader stays at the turn they were on.
  const thread = page.getByRole("region", { name: "Conversation" });
  await thread.evaluate(el => { el.scrollTop = 0; });
  const top = page.locator(".chat-turn.user").first();
  await expect(top).toHaveText("Question 5");
  const place = (await top.boundingBox())!.y;
  await page.getByRole("button", { name: "Show earlier questions (4)" }).click();
  await expect(turns).toHaveCount(24);
  await expect(page.locator(".chat-turn.user").first()).toHaveText("Question 1");
  await expect(page.getByRole("button", { name: /Show earlier questions/ })).toHaveCount(0);
  expect(Math.abs((await page.locator(".chat-turn.user").nth(4).boundingBox())!.y - place)).toBeLessThan(2);

  // A turn without an answer is asked again as the same turn of the same conversation.
  await turns.nth(20).getByRole("button", { name: "Ask again" }).click();
  await expect(turns.nth(20).getByRole("heading", { name: /^Result:/ })).toBeVisible();
  expect(asked).toHaveLength(1);
  expect(asked[0]).toMatchObject({ question: "Question 21", session: "kept", turn: "t21" });
});

test("Ask folds its list into a drawer on a narrow page, and has none where conversations are not kept", async ({ page }) => {
  await page.route(/\/api\/conversations(\?.*)?$/, route => route.fulfill({ json: { next: null, total: 1, items: [
    { id: "one", title: "An earlier conversation", started_at: new Date().toISOString(), updated_at: new Date().toISOString() }] } }));
  await page.route(/\/api\/conversations\/one(\?.*)?$/, route => route.fulfill({ status: 404, json: { detail: "No such conversation" } }));
  await page.route("**/api/ask", route => route.fulfill({ json: answer(route.request().postDataJSON().question, [[1]]) }));
  const { box, results, greeting, rail } = await openAsk(page);
  const hide = page.getByRole("button", { name: "Hide conversations" });
  const show = page.getByRole("button", { name: "Show conversations" });
  // A wide page shows the list beside the conversation, and remembers that it was folded away.
  await expect(rail).toBeVisible();
  await hide.click();
  await expect(rail).toBeHidden();
  await page.reload();
  await expect(greeting).toBeVisible();
  await expect(rail).toBeHidden();
  await show.click();
  await expect(rail).toBeVisible();
  await expect(show).toHaveCount(0);
  // Beside the open side panel the page is too narrow for both: the list waits behind its button.
  await page.getByRole("banner").getByRole("button", { name: "Assistant", exact: true }).click();
  await expect(rail).toBeHidden();
  await page.getByRole("complementary", { name: "Catalog side panel" }).getByRole("button", { name: "Close side panel" }).click();
  await expect(rail).toBeVisible();

  // On a phone it is a drawer over the conversation: it takes the keyboard, and Escape gives it back.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(rail).toBeHidden();
  await show.click();
  await expect(rail).toBeVisible();
  await expect(rail.getByRole("button", { name: "New chat" })).toBeFocused();
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await page.keyboard.press("Shift+Tab");
  await expect(rail.getByRole("button", { name: /^Actions for/ })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(rail.getByRole("button", { name: "New chat" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(rail).toBeHidden();
  await expect(show).toBeFocused();
  // Choosing a conversation closes the drawer. This one is gone, and the page says so instead of failing.
  await show.click();
  await rail.getByRole("link", { name: "An earlier conversation" }).click();
  await expect(rail).toBeHidden();
  await expect(page.getByRole("main")).toContainText("This conversation is not here");
  await expect(box).toBeVisible();
  await page.getByRole("button", { name: "Start a new chat" }).click();
  await expect(greeting).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 960 });

  // A deployment that keeps no conversations has nothing to list or reopen: the page is the conversation alone.
  await page.route("**/api/status", async route => {
    const status = await (await route.fetch()).json();
    await route.fulfill({ json: { ...status, conversations: { ...status.conversations, answering: 0 } } });
  });
  await page.reload();
  await expect(greeting).toBeVisible();
  await expect(rail).toHaveCount(0);
  await expect(page.getByRole("button", { name: /conversations$/ })).toHaveCount(0);
  await box.fill("alone");
  await box.press("Enter");
  await expect(results).toHaveCount(1);
  await expect(page).toHaveURL(/#\/ask$/);
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(greeting).toBeVisible();
});
