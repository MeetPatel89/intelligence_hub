// Agent assets: the files teams keep in Git for their agents, on a stand-in for GitHub.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { AGENT, FILES, SKILL, commit, elsewhere, repository } from "./agentFiles";

const shots = process.env.SHOTS;

async function signIn(page: Page, name: string, role: string) {
  await page.addInitScript(user => localStorage.setItem("user", JSON.stringify(user)), { name, role });
}

/** The page at three widths: no accessibility rule broken, and nothing beyond the edge. */
async function readable(page: Page, name: string) {
  for (const width of [1440, 1000, 390]) {
    await page.setViewportSize({ width, height: 900 });
    if (shots) await page.screenshot({ path: `${shots}/${name}-${width}.png`, animations: "disabled" });
    expect((await new AxeBuilder({ page }).include("main").analyze()).violations).toEqual([]);
    expect(await page.locator("main").evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  }
  await page.setViewportSize({ width: 1440, height: 900 });
}

test.describe("on repositories the suite writes", () => {
  test.skip(elsewhere, "This server was started elsewhere and has no stand-in for GitHub.");

  test("a developer syncs a repository and sees what it holds and what an agent would be given", async ({ page }) => {
    const errors: string[] = [], outside: string[] = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => { if (!request.url().startsWith("http://127.0.0.1")) outside.push(request.url()); });
    commit({ ...FILES, ".github/agents/broken.agent.md": "No front matter." });
    await signIn(page, "j.doe", "developer");
    await page.goto("/");
    await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Agent assets" }).click();
    const main = page.getByRole("main"), files = main.getByRole("table", { name: "Agent assets" });
    await expect(main).toContainText("Nothing has been read yet");
    await readable(page, "assets-unread");

    // The repository that cannot be read says why, and takes nothing from the other.
    commit({}, "drafts");
    await main.getByRole("button", { name: "Sync now data/drafts" }).click();
    await expect(main.getByRole("alert")).toContainText("GitHub shows no branch main of this repository");
    await main.getByRole("button", { name: "Sync now data/agent-files" }).click();
    await expect(main.getByRole("status").filter({ hasText: "Synced to commit" })).toContainText("8 added");
    await expect(files.getByRole("rowheader")).toHaveText(["Agents", "Instructions", "Skills", "MCP servers"]);
    await expect(files.getByRole("row", { name: /^broken/ })).toContainText("Invalid");
    await readable(page, "assets-list");

    // An agent: its text is shown and not run, and each tool it asks for has an answer.
    await files.getByRole("link", { name: "Data Steward" }).click();
    const panel = main.getByRole("region", { name: "Agent Data Steward" });
    await expect(panel.getByRole("link", { name: "Open in GitHub" })).toHaveAttribute("href",
      new RegExp(`^https://${repository}/blob/[0-9a-f]{40}/${AGENT}$`));
    const tools = panel.getByRole("table", { name: "Tools asked for and given" });
    await expect(tools.getByRole("row", { name: /catalog\/get_metric/ })).toContainText("Read one published definition");
    await expect(tools.getByRole("row", { name: /catalog\/get_lineage/ })).toContainText("binds no read of the catalog to it");
    await expect(tools.getByRole("row", { name: /Bash/ })).toContainText("It runs commands. This app runs none.");
    await expect(panel.getByRole("region", { name: "Rendered text" }).locator("b")).toHaveText("published grain");
    await expect(panel).toContainText("<script>window.ran = true</script>");
    expect(await page.evaluate(() => (window as any).ran)).toBeUndefined();
    await panel.getByRole("button", { name: "As written" }).click();
    await expect(panel.locator("pre")).toContainText("**published grain**");
    await readable(page, "assets-agent");

    // What goes with it leads on, to a text that no list names and to a server that is never contacted.
    await panel.getByRole("link", { name: "terms.md" }).click();
    await expect(main.getByRole("region", { name: "Included file terms.md" })).toContainText("A license is active when");
    await page.goBack();
    await panel.getByRole("link", { name: "catalog", exact: true }).click();
    await expect(main.getByRole("region", { name: "MCP server catalog" })).toContainText("This app never contacts a server that a file names");
    await expect(main).not.toContainText("s3cret");
    expect(errors).toEqual([]);
    expect(outside).toEqual([]);
  });

  test("filters stay in the address, and a change in Git shows after the next sync", async ({ page }) => {
    commit(FILES);
    commit({ [SKILL]: FILES[SKILL].replace("explain-metric", "draft-metric") }, "drafts");
    await signIn(page, "r.kim", "reviewer");
    await page.goto("/#/assets");
    const main = page.getByRole("main"), files = main.getByRole("table", { name: "Agent assets" });
    for (const name of ["data/agent-files", "data/drafts"]) {
      await main.getByRole("button", { name: `Sync now ${name}` }).click();
      await expect(main.getByRole("listitem").filter({ hasText: name }).getByRole("status")).toContainText(/Synced|Nothing to sync/);
    }
    await main.getByLabel("Group by").selectOption("repository");
    await expect(files.getByRole("rowheader")).toHaveText(["data/agent-files", "data/drafts"]);
    // A filter chosen before the search has caught up with the typing stays.
    await main.getByRole("searchbox", { name: /^Search names/ }).fill("-metric");
    await main.getByLabel("Kind", { exact: true }).selectOption("skill");
    await expect(page).toHaveURL(/#\/assets\?q=-metric&kind=skill&by=repository$/);
    await expect(files.getByRole("link")).toHaveText(["explain-metric", "draft-metric"]);
    await main.getByRole("button", { name: "Clear filters" }).click();
    await expect(page).toHaveURL(/#\/assets\?by=repository$/);
    await main.getByLabel("Repository", { exact: true }).selectOption(repository);
    await files.getByRole("link", { name: "explain-metric" }).click();
    const panel = main.getByRole("region", { name: "Skill explain-metric" });
    await expect(panel.getByRole("table", { name: "Files of this skill" }).getByRole("row", { name: /run\.sh/ })).toContainText("never read or run");
    // The address opens the same file again, with the filters.
    await page.reload();
    await expect(panel).toContainText("Start with the unit being counted.");
    await expect(main.getByLabel("Repository", { exact: true })).toHaveValue(repository);

    commit({ ...FILES, [SKILL]: FILES[SKILL] + "End with a reconciliation note.\n" });
    await main.getByRole("button", { name: "Sync now data/agent-files" }).click();
    await expect(main.getByRole("status").filter({ hasText: "Synced to commit" })).toContainText("1 changed.");
    await expect(panel).toContainText("End with a reconciliation note.");
    // Moved in Git: the file that was open is gone, and the page says so.
    commit({ "AGENTS.md": "Say what is unknown." });
    await main.getByRole("button", { name: "Sync now data/agent-files" }).click();
    await expect(main).toContainText("It may have been moved or removed in Git.");
  });

  test("on a narrow screen a file takes the page, and the keyboard goes there and back", async ({ page }) => {
    commit(FILES);
    await signIn(page, "j.doe", "developer");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/#/assets");
    const main = page.getByRole("main"), files = main.getByRole("table", { name: "Agent assets" });
    await main.getByRole("button", { name: "Sync now data/agent-files" }).click();
    await expect(main.getByRole("status").filter({ hasText: /Synced to commit|Nothing to sync/ })).toBeVisible();
    await files.getByRole("link", { name: "explain-metric" }).first().focus();
    await page.keyboard.press("Enter");
    await expect(main.getByRole("heading", { name: "explain-metric" })).toBeFocused();
    await expect(files).toBeHidden();
    await page.keyboard.press("Shift+Tab");
    await expect(main.getByRole("link", { name: "All agent assets" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(files).toBeVisible();
  });
});

test("people who only read the catalog are told where they meet these files", async ({ page }) => {
  for (const [name, role] of [["m.chen", "viewer"], ["a.patel", "business_owner"]]) {
    await page.goto("/");
    await page.evaluate(user => localStorage.setItem("user", JSON.stringify(user)), { name, role });
    await page.goto("/#/assets");
    await page.reload();
    await expect(page.getByRole("main")).toContainText("Agent assets are open to developers and reviewers.");
    await expect(page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Agent assets" })).toHaveCount(0);
  }
});

test("a developer is told what to set up, and what is wrong with the file", async ({ page }) => {
  const listing = { on: false, problem: null, setting: "IHUB_REPOSITORIES_FILE", reads: {}, items: [],
    profile: { id: "copilot-repository/1", label: "Copilot repository files", read_on: "2026-12-31", coverage: [] } };
  let answer: object = listing;
  await page.route("**/api/repositories", route => route.fulfill({ json: answer }));
  await signIn(page, "j.doe", "developer");
  await page.goto("/#/assets");
  const main = page.getByRole("main");
  await expect(main).toContainText("Whoever runs this app lists the repositories in a file and names it in IHUB_REPOSITORIES_FILE.");
  await readable(page, "assets-off");
  answer = { ...listing, on: true, problem: "The file IHUB_REPOSITORIES_FILE names has a mistake: in entry 2, `branch` must be the name of a branch." };
  await page.reload();
  await expect(main.getByRole("alert")).toContainText("in entry 2");
  await expect(main.getByRole("alert")).toContainText("Nothing from Git is used until the file is corrected.");
  answer = { ...listing, on: true };
  await page.reload();
  await expect(main).toContainText("The file lists no repository yet");
});
