import { expect, test, type APIResponse } from "@playwright/test";

const developer = { "X-User": "j.doe", "X-Role": "developer" };

async function json(response: APIResponse) {
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

test("publishing a table opens the assistant without sending it anything", async ({ page, request }) => {
  const domain = "publish_quietly";
  const { id: cs } = await json(await request.post("/api/changesets", { headers: developer, data: { title: "Publish quietly" } }));
  await json(await request.post("/api/edit", { headers: developer,
    data: { kind: "domain", cs_id: cs, element_id: domain, after: { name: domain, label: "Publish quietly" } } }));
  await page.addInitScript(({ cs, domain }) => {
    localStorage.setItem("local.csId", cs);
    localStorage.setItem("local.domain", domain);
  }, { cs, domain });
  const sent: unknown[] = [];
  await page.route("**/api/assistant", async route => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ json: { reply: "Assistant reply", context_sections: [], tool_log: [], proposals: [], questions: [] } });
  });

  await page.goto("/#/technical");
  await page.getByRole("complementary", { name: "Source tables" }).getByRole("button", { name: /^PRODUCER_LICENSES / }).click();
  const published = page.waitForResponse(response => new URL(response.url()).pathname === "/api/technical/publish");
  await page.getByRole("button", { name: "Create draft dataset", exact: true }).click();
  const { dataset_id: id } = await json(await published);

  // The dataset opens with the assistant beside it, ready for the user's first message.
  await expect(page).toHaveURL(new RegExp(`#/datasets/${id}$`));
  const panel = page.getByRole("complementary", { name: "Catalog side panel" });
  const thread = panel.getByRole("log", { name: "Assistant conversation" });
  await expect(panel.getByRole("textbox", { name: "Message to assistant" })).toBeVisible();
  // Publishing once queued a message after a short delay; wait well past it before checking nothing was sent.
  await page.waitForTimeout(1500);
  expect(sent).toEqual([]);
  await expect(thread.locator(".chat-turn")).toHaveCount(0);

  // A suggestion is sent only when the user chooses it.
  await panel.getByRole("button", { name: "interview", exact: true }).click();
  await expect(thread).toContainText("Assistant reply");
  expect(sent).toHaveLength(1);
});
