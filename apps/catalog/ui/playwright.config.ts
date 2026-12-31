import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { folder } from "./e2e/agentFiles";

const root = fileURLToPath(new URL("../../../", import.meta.url));
// IHUB_E2E_BASE_URL names a server that is already running on the suite's synthetic source, such as the
// image in a container (`uv run tools/check.py browser-image`). Without it the suite starts its own.
const running = process.env.IHUB_E2E_BASE_URL;
const baseURL = running || "http://127.0.0.1:18421";
export default defineConfig({
  testDir: "./e2e", workers: 1, timeout: 60000,
  outputDir: join(tmpdir(), "ihub-studio-browser-results"),
  use: { baseURL, channel: "chromium", viewport: { width: 1440, height: 960 } },
  webServer: running ? undefined : {
    command: `uv run python samples/producer_licensing/studio_demo.py --port 18421 --agent-files ${JSON.stringify(folder)}`,
    cwd: root, url: baseURL + "/api/status", reuseExistingServer: false,
    env: {
      CATALOG_IDENTITY_MODE: "demo", IHUB_CHAT_MODEL: "", IHUB_EMBEDDING_MODEL: "", LLM_MODEL: "", EMBEDDING_MODEL: "",
      IHUB_CAPTURE_CONTENT: "", IHUB_RUN_RETENTION_DAYS: "", IHUB_RUN_RESULT_ROWS: "",
      // The suite answers for GitHub Copilot itself: the server never starts the Copilot runtime of this machine.
      CATALOG_COPILOT: "off",
      // The repositories it lists are folders the suite writes (e2e/agentFiles.ts), and GitHub is never asked.
      IHUB_REPOSITORIES_FILE: "", CATALOG_GITHUB_TOKEN: "", INVESTIGATION_READS: "", INVESTIGATION_SECONDS: "",
    },
  },
});
