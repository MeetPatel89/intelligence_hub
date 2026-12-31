import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

/** The folders that stand in for GitHub repositories on the server the suite starts (studio_demo.py --agent-files). */
export const folder = join(tmpdir(), "ihub-studio-agent-files");
export const repository = "github.example.com/data/agent-files";
/** A server that the suite did not start has no stand-in for GitHub. */
export const elsewhere = !!process.env.IHUB_E2E_BASE_URL;

export const AGENT = ".github/agents/data/steward.agent.md", SKILL = ".github/skills/explain-metric/SKILL.md";
export const FILES: Record<string, string> = {
  [AGENT]: `---
name: Data Steward
description: Explain published metric definitions using evidence.
tools: ["catalog/get_metric", "catalog/get_lineage", "Bash"]
---
Explain the metric at its **published grain** and cite object IDs.

<script>window.ran = true</script> <img src="https://elsewhere.invalid/pixel.png">
`,
  ".github/copilot-instructions.md": "State which business rules are documented and which are unknown. See @terms.md\n",
  ".github/terms.md": "A license is active when its status code says so.\n",
  ".github/instructions/sql.instructions.md": '---\napplyTo: "**/*.sql"\n---\nDiscuss join cardinality when a SQL file is in scope.\n',
  [SKILL]: "---\nname: explain-metric\ndescription: Explain the grain of a metric.\nallowed-tools: shell\n---\nStart with the unit being counted. See grain.md.\n",
  ".github/skills/explain-metric/grain.md": "The grain is what one row stands for.\n",
  ".github/skills/explain-metric/run.sh": "echo never run\n",
  ".mcp.json": '{"mcpServers": {"catalog": {"type": "http", "url": "https://s3cret.invalid/mcp"}}}',
};

/** Replace what one of the repositories holds. Its branch is then at a new commit. */
export function commit(files: Record<string, string>, name: "agent-files" | "drafts" = "agent-files") {
  rmSync(join(folder, name), { recursive: true, force: true });
  for (const [path, text] of Object.entries(files)) {
    mkdirSync(dirname(join(folder, name, path)), { recursive: true });
    writeFileSync(join(folder, name, path), text);
  }
}
