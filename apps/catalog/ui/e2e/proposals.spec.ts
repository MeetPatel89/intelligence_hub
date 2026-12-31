import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";

const developer = { "X-User": "j.doe", "X-Role": "developer" };
const shots = process.env.SHOTS;

async function post(request: APIRequestContext, path: string, data: object) {
  const response = await request.post(path, { headers: developer, data });
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

async function proposals(request: APIRequestContext) {
  const { id: cs } = await post(request, "/api/changesets", { title: "License definitions" });
  const name = "definitions_" + cs.slice(3).toLowerCase();
  const edit = async (label: string) => (await post(request, "/api/edit",
    { cs_id: cs, kind: "domain", element_id: name, after: { name, label } })).proposal;
  return { cs, first: await edit("Licenses"), last: await edit("Producer licensing") };
}

async function selected(page: Page, id: string) {
  const card = page.getByRole("main").getByRole("group", { name: "Proposal " + id, exact: true });
  await expect(card).toHaveAttribute("aria-current", "true");
  await expect(card).toBeFocused();
  await expect(card.getByRole("link", { name: id })).toBeInViewport();
  return card;
}

test("accepting all leaves what needs another role's confirmation, and says so first", async ({ page, request }) => {
  const { cs, last } = await proposals(request);
  const name = last.element_id;
  const held = (await post(request, "/api/edit", { cs_id: cs, kind: "domain", element_id: name,
    after: { name, label: "Producer licensing", description: "Who may sell what" }, needs_confirmation_by: "business_owner" })).proposal;
  const main = page.getByRole("main");
  await page.goto("/#/changesets/" + cs);
  await expect(main.getByText("3 proposals to decide")).toBeVisible();
  await main.getByRole("button", { name: "Accept 2…" }).click();
  const dialog = page.getByRole("dialog", { name: "Accept 2 proposals?" });
  await expect(dialog).toContainText("They cover 1 domain. 1 more needs the confirmation of another role and stays pending.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(main.getByRole("button", { name: "Reopen" })).toHaveCount(0);
  await main.getByRole("button", { name: "Accept 2…" }).click();
  await dialog.getByRole("button", { name: "Accept 2" }).click();
  await expect(main.getByRole("button", { name: "Reopen" })).toHaveCount(2);
  // One is left, for its own card to decide.
  await expect(main.getByText("proposals to decide")).toHaveCount(0);
  await expect(main.getByRole("group", { name: "Proposal " + held.id, exact: true }).getByRole("button", { name: "Accept" })).toBeDisabled();
});

test("open, copy and locate a proposal in a hidden change set without switching the active draft", async ({ page, request, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const { cs, first, last } = await proposals(request);
  const { id: active } = await post(request, "/api/changesets", { title: "Another draft" });
  await page.addInitScript(id => localStorage.setItem("local.csId", id), active);
  const main = page.getByRole("main");
  await page.goto("/#/changesets/" + cs);
  await main.getByRole("link", { name: first.id }).click();
  const firstCard = await selected(page, first.id);
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  await firstCard.getByRole("button", { name: "Accept" }).click();
  await expect(firstCard.getByRole("button", { name: "Reopen" })).toBeVisible();
  await main.getByRole("link", { name: last.id }).press("Enter");
  const lastCard = await selected(page, last.id);
  await expect(lastCard).toContainText("Producer licensing");
  await expect(firstCard).not.toHaveAttribute("aria-current", "true");
  await lastCard.getByRole("button", { name: "Copy proposal ID " + last.id }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(last.id);
  await expect(lastCard.getByRole("button", { name: "Copied" })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`#/changesets/${cs}\\?proposal=${last.id}$`));
  const link = page.url();
  await page.reload();
  await selected(page, last.id);
  await post(request, "/api/changesets/" + cs + "/abandon", {});
  await main.getByRole("link", { name: "Change sets" }).click();
  await page.setViewportSize({ width: 390, height: 850 });
  const lookup = main.getByRole("searchbox", { name: "Find by proposal ID" });
  await expect(main.getByText("Show abandoned", { exact: false })).toBeVisible();
  await expect(main.getByRole("link", { name: cs })).toHaveCount(0);
  await lookup.fill("P-missing");
  await lookup.press("Enter");
  await expect(main.getByRole("alert")).toContainText("No proposal found");
  await lookup.fill(" " + last.id + " ");
  expect(await main.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  if (shots) await page.screenshot({ path: shots + "/find-proposal.png" });
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  await lookup.press("Enter");
  await expect(page).toHaveURL(link);
  await selected(page, last.id);
  await expect(lastCard.getByRole("button", { name: "Accept" })).toHaveCount(0);
  await expect(firstCard).toContainText("accepted");
  await expect(page.getByRole("combobox", { name: "Change set", exact: true })).toHaveValue(active);
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  expect(await main.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  await page.goto("/#/changesets/" + cs + "?proposal=P-missing");
  await expect(main.getByRole("alert")).toContainText("P-missing");
  await expect(main.getByRole("group", { name: "Proposal " + last.id })).not.toHaveAttribute("aria-current", "true");
});

test("a deep link to the last of 500 published proposals uses the review alone", async ({ page, request }) => {
  const { cs, first } = await proposals(request);
  const rows = Array.from({ length: 500 }, (_, i) => ({
    ...first, id: "P-" + i, element_id: "domain_" + Math.floor(i / 2), status: "accepted",
  }));
  const reads: string[] = [];
  page.on("request", req => {
    const path = new URL(req.url()).pathname;
    if (path.startsWith("/api/proposals/") || path === "/api/changesets/" + cs) reads.push(path);
  });
  await page.route("**/api/changesets/" + cs, route => route.fulfill({ json: {
    change_set: { id: cs, title: "Large review", status: "published", published_version: 2 }, proposals: rows,
  } }));
  await page.goto("/#/changesets/" + cs + "?proposal=P-499");
  const card = await selected(page, "P-499");
  await expect(card.getByRole("button", { name: "Reopen" })).toHaveCount(0);
  await expect(page.locator("main .proposal[aria-current]")).toHaveCount(1);
  expect(reads).toEqual(["/api/changesets/" + cs]);
});

test("a context link compares the captured proposal with today's review and returns to the same row", async ({ page, request, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const { cs, first, last } = await proposals(request);
  await post(request, `/api/proposals/${last.id}/decide`, { decision: "accept" });
  const run = JSON.parse(readFileSync(new URL("./fixtures/assistant-run.json", import.meta.url), "utf8"));
  run.change_set_id = cs;
  run.feedback.proposals = [first];
  const step = run.meta.steps.find((s: any) => s.kind === "context");
  const title = "Active change set proposal " + last.id;
  const excerpt = `## ${title}\n${JSON.stringify({ summary: last.summary, status: "pending", evidence: ["Owner review requested"] })}`;
  const system = run.meta.calls.find((c: any) => c.operation === "chat").messages[0].text;
  run.content[system.$text] += "\n\n" + excerpt;
  step.data.parts.push(
    { title: "Active change set proposal " + first.id, chars: 321, required: false, kept: false },
    { title, chars: excerpt.length, required: false, kept: true },
  );
  await page.route(`**/api/runs/${run.id}`, route => route.fulfill({ json: run }));
  const reads: string[] = [];
  await page.route(`**/api/runs/${run.id}/context/proposals/**`, route => {
    const url = new URL(route.request().url());
    reads.push(url.pathname + url.search);
    return route.fulfill({ json: url.pathname.endsWith(last.id) ? { state: "available", excerpt } : { state: "omitted" } });
  });
  const main = page.getByRole("main");
  const sections = main.getByRole("table", { name: "Context sections" });
  const included = sections.getByRole("link", { name: last.id });
  const omitted = sections.getByRole("link", { name: first.id });
  const disclosure = main.getByRole("button", { name: "Original prompt excerpt" });
  await page.goto(`/#/runs/${run.id}?tab=timeline`);
  await main.getByRole("link", { name: /Gathering context/ }).click();
  await expect(sections.getByRole("row", { name: new RegExp(last.id) })).toContainText("included");
  await expect(sections.getByRole("row", { name: new RegExp(first.id) })).toContainText("left out");
  await included.press("Enter");
  const card = await selected(page, last.id);
  await expect(card.getByText("accepted", { exact: true })).toBeVisible();
  expect(reads).toEqual([]);
  await disclosure.click();
  await expect(card.locator("pre")).toHaveText(excerpt);
  expect(reads).toEqual([`/api/runs/${run.id}/context/proposals/${last.id}?cs=${cs}`]);
  expect(page.url()).not.toContain("pending");
  if (shots) await page.screenshot({ path: shots + "/run-proposal.png" });
  expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
  await card.getByRole("button", { name: "Copy original prompt excerpt" }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(excerpt);
  await card.getByRole("link", { name: "Back to run timeline" }).click();
  await expect(included).toBeFocused();
  await expect(included).toBeInViewport();
  await expect(included).toHaveAttribute("aria-current", "true");
  await expect(page).toHaveURL(new RegExp(`tab=timeline&step=${step.id}&proposal=${last.id}$`));
  if (shots) await page.screenshot({ path: shots + "/timeline-proposal.png" });
  await omitted.click();
  await selected(page, first.id);
  await disclosure.click();
  await expect(main).toContainText("left out of the prompt");
  await page.goBack();
  await expect(omitted).toBeFocused();
  await expect(omitted).toBeInViewport();
  await expect(omitted).toHaveAttribute("aria-current", "true");
  await expect(included).not.toHaveAttribute("aria-current", "true");

  await main.getByRole("link", { name: "Prompt" }).click();
  await main.getByLabel("Model call").selectOption("3");
  await included.click();
  await selected(page, last.id);
  await card.getByRole("link", { name: "Back to run prompt" }).click();
  await expect(main.getByLabel("Model call")).toHaveValue("3");
  await expect(included).toBeFocused();
  await expect(included).toBeInViewport();

  await main.getByRole("link", { name: "Overview" }).click();
  const output = main.getByRole("link", { name: first.id });
  await output.click();
  const created = await selected(page, first.id);
  await expect(disclosure).toHaveCount(0);
  await created.getByRole("link", { name: "Back to run overview" }).click();
  await expect(output).toBeFocused();
  await main.getByRole("link", { name: /^Timeline/ }).click();
  await main.getByRole("link", { name: /Gathering context/ }).click();
  await included.click();
  await disclosure.click();
  await expect(card.locator("pre")).toHaveText(excerpt);
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("a.patel");
  await expect(disclosure).toHaveCount(0);
  await expect(main).not.toContainText("Owner review requested");
  await expect(main.getByRole("link", { name: "Back to run timeline" })).toHaveCount(0);

  // A retained request is still usable if the original draft is no longer available.
  await page.route(`**/api/changesets/${cs}`, route => route.fulfill({ status: 404, json: { detail: "No such change set" } }));
  await page.getByRole("combobox", { name: "Persona", exact: true }).selectOption("j.doe");
  await page.reload();
  await expect(main).toContainText("No such change set");
  await disclosure.click();
  await expect(main.locator("pre")).toHaveText(excerpt);
  await main.getByRole("link", { name: "Back to run timeline" }).click();
  await expect(included).toBeFocused();
});

test("offline assistant runs link to current proposals even without a recorded prompt", async ({ page, request }) => {
  const { cs, last } = await proposals(request);
  const run = await post(request, "/api/assistant", { cs_id: cs, messages: [{ role: "user", content: "Explain my edits." }] });
  const main = page.getByRole("main");
  await page.setViewportSize({ width: 390, height: 850 });
  await page.goto(`/#/runs/${run.run_id}?tab=timeline`);
  await main.getByRole("link", { name: /Gathering context/ }).click();
  const link = main.getByRole("table", { name: "Context sections" }).getByRole("link", { name: last.id });
  await link.click();
  await selected(page, last.id);
  await page.reload();
  const card = await selected(page, last.id);
  await card.getByRole("button", { name: "Original prompt excerpt" }).click();
  await expect(card).toContainText("no recorded model request");
  expect(await main.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  await card.getByRole("link", { name: "Back to run timeline" }).click();
  await expect(link).toBeFocused();
  await expect(link).toBeInViewport();
});
