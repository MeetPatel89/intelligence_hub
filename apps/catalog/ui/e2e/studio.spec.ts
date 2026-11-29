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
  await expect(page.getByRole("table")).toContainText("Count distinct tuples");
  await page.getByRole("button",{name:"Select all findings"}).click();
  await page.getByRole("button",{name:/Stage selected/}).click();
  await expect(page.getByText(/objects in draft/)).toBeVisible();
  await page.locator(".user-select").selectOption("a.patel");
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
  await page.locator(".user-select").selectOption("r.kim");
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
  await page.getByRole("link", {name:"Verify / ask",exact:true}).click();
  const question = page.locator("main form").first();
  await question.locator("input").fill("How many active agent licenses are there?");
  await question.getByRole("button").click();
  await expect(page.locator("main")).toContainText("published_recipe");
  await expect(page.locator("main tbody td").last()).toHaveText("2");
  await page.setViewportSize({width:390,height:844});
  await page.goto("/#/studio");
  await expect(page.getByRole("heading",{name:"Knowledge Studio"})).toBeVisible();
  expect(await page.locator(".studio").evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
  expect(errors).toEqual([]);
});
