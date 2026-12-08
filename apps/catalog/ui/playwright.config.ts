import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";
import { join } from "node:path";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const baseURL = "http://127.0.0.1:18421";
export default defineConfig({
  testDir: "./e2e", workers: 1, timeout: 60000,
  outputDir: join(tmpdir(), "ihub-studio-browser-results"),
  use: { baseURL, channel: "chromium", viewport: { width: 1440, height: 960 } },
  webServer: {
    command: "uv run python samples/producer_licensing/studio_demo.py --port 18421",
    cwd: root, url: baseURL + "/api/status", reuseExistingServer: false,
    env: {
      CATALOG_IDENTITY_MODE: "demo", IHUB_CHAT_MODEL: "", IHUB_EMBEDDING_MODEL: "", LLM_MODEL: "", EMBEDDING_MODEL: "",
      IHUB_CAPTURE_CONTENT: "", IHUB_RUN_RETENTION_DAYS: "", IHUB_RUN_RESULT_ROWS: "",
    },
  },
});
