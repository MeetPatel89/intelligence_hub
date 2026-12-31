# ihub-assets

Reads what a repository keeps for a coding assistant: its agents, instructions,
skills and declared MCP servers. The one set of rules it knows today is GitHub
Copilot's. It depends on PyYAML alone. It knows nothing of the catalog, of a Git
host or of a model, contacts nobody and runs nothing it reads.

```python
from ihub_assets import copilot, read
from ihub_assets.testing import Repository

repository = Repository({
    ".github/agents/data/steward.agent.md": "---\ndescription: Explains definitions.\ntools: [catalog/get_metric]\n---\nCite IDs.",
    ".github/copilot-instructions.md": "Say what is documented and what is unknown.",
    ".github/instructions/sql.instructions.md": "---\napplyTo: '**/*.sql'\n---\nDiscuss join cardinality.",
})
inventory = read(repository, repository.resolve("main"))
agent = inventory.assets[0]
agent.detail.id                                      # data--steward
agent.detail.tools                                   # ToolRequest(mode='list', selectors=('catalog/get_metric',))
given, left_out = copilot.applicable(inventory.assets)
[one.asset.path for one in given]                    # ['.github/copilot-instructions.md']
left_out[0].reason                                   # 'It applies to **/*.sql, and no file is named'
```

Three things are kept apart so that each can be replaced alone:

- A **source** says where the bytes are: which commit a branch is at, the files of
  that commit, one file's content (`ihub_assets.Source`). The application brings a
  client of its Git host. For tests, `ihub_assets.testing.Repository` is one in
  memory, and `Folder` one that is a folder of this machine.
- A **profile** says what a file means: `ihub_assets.copilot`. `read` takes another
  module with the same functions as `profile=`.
- What is done with the result belongs to the caller.

`read` takes one commit and returns an `Inventory`, or raises. It never returns part
of a repository, so a failure cannot be mistaken for files that were deleted.

## An asset

| Field | Meaning |
| --- | --- |
| `kind`, `path`, `item` | Its key. `item` names a server in a file that declares several. The name people see (`name`) is never a key |
| `digest` | Git's digest of the file or, for a skill, a digest over every file of its folder |
| `body` | Markdown a model may be given, without front matter. Empty for a server, and for a file whose text cannot be told from its settings |
| `detail` | Facts typed by kind: `Agent`, `Instruction`, `Skill`, `Server`, `Prompt`, `File`. `detail_to_json` and `detail_from_json` keep them |
| `problems` | What the file's owner should know, in sentences |
| `state` | `ready`; `listed` (shown, takes no part in a run); `incompatible` (well formed, not for this use); `invalid` |

Configuration is read to tell what it is and then dropped. Of an MCP server only the
name, the transport and the tool names it is narrowed to are kept: no command,
argument, address, header or environment value reaches an asset, a problem or an
error. A message about a malformed file gives the line and never the text. Fields
that are not acted on are named without their values.

Such settings can also stand where a text should be: under a blank line or a comment
that comes before the front matter, in front matter that is never closed, or in the
lines of a description. An agent, a skill, a prompt file, an instruction for some files
or a text that another file brings in is then `invalid` and keeps no text. A text that
only speaks of such settings has them in a code block.

## The Copilot repository profile

`copilot.PROFILE` is `copilot-repository/2`. It follows Copilot CLI as GitHub's guides
described it on 2026-12-31. Raise the number when a rule changes, so that whatever was
kept from an earlier reading is read again.

| Kind | Files | Rules |
| --- | --- | --- |
| Agent | `.github/agents/**/*.agent.md` and `*.md` | The ID is the path below `agents` without the suffix, with `--` for each folder. `description` is required. `tools` left out, `["*"]`, a list and `[]` stay four different requests. An agent made for the editor (`target: vscode`), one a person cannot pick (`user-invocable: false`), and two with one ID cannot be used |
| Instruction | `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md`, `.claude/CLAUDE.md`, `GEMINI.md`, in any folder | Applies at the root, in the folder worked in and those above it, and along the path of a named file |
| Instruction | `.github/instructions/**/*.instructions.md` | Applies to named files that `applyTo` matches. Left out with `excludeAgent: cloud-agent`, which Copilot CLI also honours |
| Included file | `@path` in the first four files above, and in what they include | Read from the same commit, inside the repository, at most five deep, and only Markdown or plain text, without its front matter. Anything else is said and not read |
| Skill | `SKILL.md` in a folder of `.github/skills`, `.agents/skills` or `.claude/skills` | `name` and `description` are required. Markdown and text files that its text names are read with it. Scripts and all other files are listed and never read or run. `allowed-tools` is a hint that grants nothing |
| MCP server | `.mcp.json` and `.github/mcp.json` in any folder, `mcp-servers` of an agent | Listed. For one name the agent's own declaration comes first, then the nearest folder's, and `.mcp.json` before `.github/mcp.json` |
| Editor's files | `.vscode/mcp.json`, `.github/prompts/**/*.prompt.md` | Listed only |

Personal, organization, enterprise, editor and cloud settings are not in the
repository. Nothing is known or claimed about them (`copilot.COVERAGE`).

`copilot.related` names what goes with an asset: the instructions an agent is
always given and the servers whose tools it asks for, the agents that ask for a
server, the texts that one file brings in and the files that bring it in.

Where Copilot's guides define nothing, the profile chooses, and `copilot.py` says so:
the order instructions are given in, that a pattern in a folder's own
`.github/instructions` counts from that folder and from the root, and that an
instruction for every file applies also when none is named. Where a choice would change
what an agent may do, it refuses instead: an `applyTo` pattern it cannot read stops a
run that names files, since nobody can tell whether it applies. A field that would
limit a file and is nearly spelled right (`Tools`, `tool`, `user_invocable`, `applyto`)
makes the file `invalid` and names the right spelling: passed over, it would leave an agent
more than its author meant.

YAML and JSON are read strictly: no tag, anchor or alias, no name twice, and limits on
length and depth. A value such as `**/*.sql` needs quotes in YAML, and the message says
so.

## Limits

`Limits` bounds one reading: a million files looked at by name, 1,000 files read, 200 KB
a file, 10 MB in all, 5,000 agents, skills, instructions and servers declared, 200 files
a skill, two minutes, six reads at a time. Reaching one ends the reading with a
`SourceError`, except for a single large file or skill, which is marked `invalid`. The
two minutes include making sense of the files. `progress` is called all along, and can
end the reading by raising. Links and submodules are never followed.

One file can also ask for too much, and is `invalid` then: 100 files named with `@`, 100
servers, 500 tools of an agent, and 50 patterns of 400 characters, which stand for at most
100 once each `{a,b}` is written out. A pattern is compared in time that grows with its
length and the path's, whatever stars it has.
