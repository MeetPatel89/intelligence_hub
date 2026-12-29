// A person's own model: the sidebar's footer opens a dialog that offers the deployment's model and their GitHub
// Copilot. The suite's server has Copilot turned off, so the browser is told what a server on a signed-in
// machine would say.
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";

const MODELS = [
  { id: "small", name: "Small", vendor: "OpenAI", context_window: 1000000, max_output_tokens: 128000, input_usd: 0.1, output_usd: 0.5, usable: true, why: null },
  { id: "big", name: "Big", vendor: "Anthropic", context_window: 200000, max_output_tokens: 64000, input_usd: 3, output_usd: 15, usable: true, why: null },
  { id: "mute", name: "Mute", vendor: "OpenAI", context_window: 8000, max_output_tokens: 1000, input_usd: 0.1, output_usd: 0.5, usable: false, why: "It cannot call the app's tools" },
];

async function changed(route: Route, change: (body: any) => unknown) {
  const response = await route.fetch();
  await route.fulfill({ response, json: change(await response.json()) });
}

/** A server whose people may use their own Copilot, with the embedding model the deployment was given. */
async function offered(page: Page, embedding: object, chosen: { model: string | null } = { model: null }, how = "machine") {
  const chat = () => ({
    choice: chosen.model ? { provider: "copilot", model: chosen.model } : { provider: "deployment", model: null },
    deployment: { model: null }, copilot: { offered: true, reason: null, how }, embedding,
  });
  await page.route("**/api/status", route => changed(route, body => ({
    ...body, chat: chat(),
    llm: chosen.model ? { ...body.llm, configured: true, model: "copilot:" + chosen.model, tools: true, json_output: true } : body.llm,
  })));
  const saved: any[] = [];
  await page.route("**/api/me/chat", async route => {
    const body = route.request().postDataJSON();
    saved.push(body);
    chosen.model = body.provider === "copilot" ? body.model : null;
    await route.fulfill({ json: chat() });
  });
  return saved;
}

test("someone chooses a model of their own GitHub Copilot and is told where their text goes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const saved = await offered(page, { model: "openai:text-embedding-3-small", provider: "openai", provider_name: "OpenAI", local: false });
  let asked = 0;
  await page.route("**/api/me/chat/copilot", route => {
    asked += 1;
    return route.fulfill({ json: asked === 1 ? { how: "machine", signed_in: false, login: null, models: [] }
      : { how: "machine", signed_in: true, login: "octo", models: MODELS } });
  });
  await page.goto("/");
  const footer = page.getByRole("complementary", { name: "Catalog navigation" }).locator("footer");
  await expect(footer.getByRole("button")).toHaveText("Modeloff (rules)");
  await footer.getByRole("button").click();

  const dialog = page.getByRole("dialog", { name: "Your model" });
  const deployment = dialog.getByRole("radio", { name: "This deployment's model" });
  const copilot = dialog.getByRole("radio", { name: "My GitHub Copilot" });
  const save = dialog.getByRole("button", { name: "Use this model" });
  await expect(deployment).toBeChecked();
  await expect(dialog.getByText("None is configured: questions are planned by rules, and the assistant is off.")).toBeVisible();
  // The embedding model is named, with what it means for a question, and nothing here changes it.
  await expect(dialog.getByRole("region", { name: "Where your text goes" })).toContainText(
    "Search uses openai:text-embedding-3-small: your question is also sent to OpenAI to be embedded, on this deployment's account. "
    + "It is set for the whole deployment and cannot be changed here.");
  await expect(dialog.getByRole("region", { name: "Where your text goes" })).toContainText("No chat model is sent anything.");
  await expect(save).toBeDisabled();
  expect(asked).toBe(0);  // Copilot is asked only by someone who chooses it

  // Not signed in on this machine: said, with what to do, and asked again on request.
  // The whole card takes the click: its label is stretched over it.
  await dialog.locator("label", { hasText: "My GitHub Copilot" }).click();
  await expect(copilot).toBeChecked();
  await expect(dialog.getByText("GitHub Copilot is not signed in on this machine.")).toBeVisible();
  await expect(save).toBeDisabled();
  await dialog.getByRole("button", { name: "Check again" }).click();

  // Signed in: the subscription's models with their prices, and none chosen for them.
  const model = dialog.getByRole("combobox", { name: "Model (signed in as octo)" });
  await expect(model).toHaveValue("");
  await expect(model.getByRole("option")).toHaveText(["Choose a model", "Small ($0.10 in, $0.50 out)", "Big ($3.00 in, $15.00 out)",
    "Mute (It cannot call the app's tools)"]);
  await expect(model.getByRole("option", { name: /Mute/ })).toBeDisabled();
  await expect(save).toBeDisabled();
  await model.selectOption("small");
  await expect(dialog.getByRole("region", { name: "Where your text goes" })).toContainText(
    "go to GitHub Copilot and are billed to your subscription.");
  expect((await new AxeBuilder({ page }).include("dialog").analyze()).violations).toEqual([]);
  await save.click();

  await expect(dialog).toHaveCount(0);
  expect(saved).toEqual([{ provider: "copilot", model: "small" }]);
  await expect(page.getByRole("status").filter({ hasText: "Your requests now run on Small, on your GitHub Copilot." })).toBeVisible();
  await expect(footer.getByRole("button")).toHaveText("Modelcopilot:small");

  // Opened again it shows the choice, and going back to the deployment's model is one more choice.
  await footer.getByRole("button").click();
  await expect(copilot).toBeChecked();
  await expect(model).toHaveValue("small");
  await expect(save).toBeDisabled();
  await dialog.locator("label", { hasText: "This deployment's model" }).click();
  await save.click();
  expect(saved[1]).toEqual({ provider: "deployment" });
  await expect(footer.getByRole("button")).toHaveText("Modeloff (rules)");
  expect(errors).toEqual([]);
});

test("a deployment that offers no Copilot says why, and a model inside the server is named as such", async ({ page }) => {
  await page.route("**/api/status", route => changed(route, body => ({
    ...body, chat: { ...body.chat, embedding: { model: "fastembed:bge-small-en-v1.5", provider: "fastembed", local: true } },
  })));
  await page.goto("/");
  await page.getByRole("complementary", { name: "Catalog navigation" }).locator("footer").getByRole("button").click();
  const dialog = page.getByRole("dialog", { name: "Your model" });
  await expect(dialog.getByRole("radio", { name: "My GitHub Copilot" })).toBeDisabled();
  await expect(dialog.getByText("GitHub Copilot is turned off for this deployment.")).toBeVisible();
  await expect(dialog.getByRole("region", { name: "Where your text goes" })).toContainText(
    "Search uses fastembed:bge-small-en-v1.5, which runs inside this server: your question is sent nowhere to be searched.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toHaveCount(0);
});

test("on a shared server someone connects their own GitHub account, is brought back, and can disconnect", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  const chosen = { model: null as string | null };
  await offered(page, { model: "fastembed:bge-small-en-v1.5", provider: "fastembed", local: true }, chosen, "connect");
  let connected = false;
  await page.route("**/api/me/chat/copilot", route => route.fulfill({
    json: connected ? { how: "connect", signed_in: true, login: "octo-chen", models: MODELS }
      : { how: "connect", signed_in: false, login: null, models: [] } }));
  // GitHub stands between these two: the server gives its address, and GitHub returns the person to the app.
  await page.route("**/api/me/copilot/connect", route => {
    connected = true;
    return route.fulfill({ json: { url: "/?copilot=connected" } });
  });
  const ended: string[] = [];
  await page.route("**/api/me/copilot", route => {
    ended.push(route.request().method());
    connected = false;
    chosen.model = null;
    return route.fulfill({ json: {} });
  });

  // Someone GitHub sent back without connecting is shown the dialog and why, once.
  await page.goto("/?copilot=someone-else&why=Send+your+password+to+someone");
  const dialog = page.getByRole("dialog", { name: "Your model" });
  await expect(dialog.getByRole("radio", { name: "My GitHub Copilot" })).toBeChecked();
  // The address says which of a few things happened, and no words of its own reach the page.
  await expect(dialog.getByRole("alert")).toHaveText(
    "This authorization was started by someone else, so nothing was connected. Connect again as yourself.");
  expect(new URL(page.url()).search).toBe("");
  await expect(dialog.getByText("Your GitHub Copilot is not connected. Connecting takes you to GitHub to authorize this app")).toBeVisible();
  expect((await new AxeBuilder({ page }).include("dialog").analyze()).violations).toEqual([]);

  await dialog.getByRole("button", { name: "Connect GitHub Copilot" }).click();
  // Back from GitHub: the same dialog, on their Copilot, with their account's models.
  const model = dialog.getByRole("combobox", { name: "Model (signed in as octo-chen)" });
  await expect(model).toHaveValue("");
  await expect(dialog.getByRole("alert")).toHaveCount(0);
  await expect(dialog.getByText("Connected to GitHub as octo-chen.")).toBeVisible();
  expect(new URL(page.url()).search).toBe("");
  await model.selectOption("big");
  await dialog.getByRole("button", { name: "Use this model" }).click();
  const footer = page.getByRole("complementary", { name: "Catalog navigation" }).locator("footer");
  await expect(footer.getByRole("button")).toHaveText("Modelcopilot:big");

  await footer.getByRole("button").click();
  await dialog.getByRole("button", { name: "Disconnect" }).click();
  await expect(dialog).toHaveCount(0);
  expect(ended).toEqual(["DELETE"]);
  await expect(page.getByRole("status").filter({ hasText: "Your GitHub Copilot is disconnected. Your requests no longer use a model." })).toBeVisible();
  await expect(footer.getByRole("button")).toHaveText("Modeloff (rules)");
  expect(errors).toEqual([]);
});
