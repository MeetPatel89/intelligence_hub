# Investigations

An investigation answers a question about one definition of the catalog with an agent and a skill that a team
keeps in Git for GitHub Copilot. The chat model chooses which definitions to read next. The app decides what it
may read, checks what the answer cites, and lists what nobody has explained yet.

This note records what was decided before the feature was built, and how its parts fit together. It is kept up to
date with the code.

**An example, on the licensing sample.** The analyst `m.chen` opens the metric *Active licenses*, picks the agent
*Data Steward* and the skill *explain-metric*, and asks what counts as an active license. A preview names the files
and their commit, the definitions supplied, the reads allowed, and what was left out with the reason. The answer
says "A license counts when its status code is A" and links to *Active licenses* and *Licenses*. Below it is an
open point: code S appears in the data, and *License status* does not explain it. When a developer changes the
skill in Git and the app syncs, the next run uses the new text and the old run still names the old commit.

## What there was, and what was missing

| Needed | Already there | Missing |
| --- | --- | --- |
| Published definitions with stable references and versions | `ihub_semantic.store`, `model`, `refs`, `deps` | |
| A chat model behind one interface, with budgets and accounting | `ihub_core`, `ihub_semantic.ai`, `accounting`, `budgets` | |
| A record of each run, and live progress | `ihub_semantic.runlog`, `tracing`, `catalog_api.streaming` | A person's list of their own investigations |
| Facts about the data that nobody explained | Data checks and their kept results (`ihub_semantic.checks`) | Reading them for one object, beside what the catalog itself leaves open |
| An inbox for the owners of a definition | `store.create_question`, the Issues page | A way in for a person who only reads the catalog |
| People and roles | `catalog_api.auth`: business owner, developer, reviewer, viewer | |
| Reading a repository | Nothing: no code read a Git host | A read-only client, a place for what it read |
| Reading Copilot's files | Nothing: no code read an agent, a skill, an instruction or an MCP file | The rules those files follow |

## Decisions

1. **The deployment is the workspace.** The app has one catalog and no teams inside it. Who may see what stays with
   the roles there are. Workspaces belong to the design of roles, which comes later.
2. **Repositories are listed in one file that Git ignores**, named by `IHUB_REPOSITORIES_FILE`, as model prices are.
   An entry gives the address, the branch, and which read of the catalog each tool name of that repository stands
   for. There is no page to edit it. Without the file the feature is off and nothing of it shows.
3. **The branch in the file is what is trusted.** A run uses the files of that branch and of no other, as the last
   sync read them. A shared deployment names the branch that changes reach through review. A developer names the
   branch they work on, on their own machine.
4. **Listing a repository opens it to everyone who uses the app**, unless its entry says `developers`. That the app
   can fetch a file is not taken as leave to show it: the entry is.
5. **A file asks for a tool and never grants one.** A run gets the reads that its agent asks for *and* the entry
   binds *and* the app offers *and* the person may use. Nothing else, whatever a file or the model says.
6. **The app finds the gaps, not the model.** Codes in the data that no value mapping explains, a dataset without
   a key or a row meaning, a data check that failed or never ran, a definition nobody reviewed: each is read from the
   catalog and from kept check results. A run checks no data itself.
7. **A preview expires only when something it uses changed.** Its fingerprint is made of what would be sent, in five
   parts: the team's files, the definitions with what is open about them, the reads and limits, the chat model, and
   the app's own rules. A sync or a publish that touches none of them leaves it valid.
8. **`@file` includes are followed** in `AGENTS.md`, `CLAUDE.md` and `copilot-instructions.md`, as Copilot CLI does:
   from the same commit, inside the repository, prose only and without its front matter.
9. **An MCP server that a file declares is listed and never contacted.** Its address, command, arguments, headers
   and environment are not kept, shown or logged. A file that has them where its text should be, such as an agent
   whose front matter starts below a comment, is refused, and its text is not kept. `.vscode/mcp.json` is listed and
   takes no part in a run.
10. **The runtime is this app.** It is labelled "Application runtime · Copilot repository assets" wherever it shows,
    because reusing Copilot's files is not running Copilot.
11. **The app reads GitHub's REST API itself.** A sync asks where the branch is, for the list of that commit's files,
    and for the content of each file it needs. GitHub's command-line tool `gh` gives the sign-in on a person's own
    machine and is used for nothing else, so a container and a server do without it. GitHub's GraphQL API could fetch
    many files in one request, but lists one folder at a time and has no content for a file that is not text. It is
    worth a second way of reading only when a sync takes too long: 17 files took two seconds.

## Modules, and who owns which data

```mermaid
flowchart TD
    accTitle: Modules of an investigation
    accDescr: The app reads GitHub and serves the pages. The semantic library keeps what was read, plans and runs. The assets library knows Copilot's file rules and nothing of the catalog.
    ui["React UI: Agent assets, Investigate"] --> routes["catalog_api.assets, catalog_api.investigations"]
    routes --> repos["catalog_api.repositories: the file, a sync"]
    repos --> github["catalog_api.github: read-only REST client"]
    routes --> plan["ihub_semantic.investigation: plan, reads, gaps, loop, citations"]
    repos --> kept["ihub_semantic.asset_store: complete snapshots"]
    plan --> kept
    plan --> catalog["ihub_semantic.store, checks: published definitions"]
    plan --> chat["ihub_core.ChatModel through the accountant"]
    kept --> assets["ihub_assets: Copilot repository profile"]
    plan --> assets
    github -. implements .-> source["ihub_assets.Source"]
    assets --> source
```

Three choices stay independent: where the bytes are (a `Source`; here GitHub), what a file means (a profile; here
Copilot's), and what runs the plan (the app's own chat model). `ihub_assets` imports nothing of the catalog, so the
rules of another tool can be added beside Copilot's.

| Data | Kept by | Where |
| --- | --- | --- |
| Agents, instructions, skills, MCP declarations | The team, in Git | Their repository. The app never writes there |
| Which repositories, branches and tool bindings | Whoever runs the deployment | The file `IHUB_REPOSITORIES_FILE` names |
| What a sync read: one complete snapshot, and the few before it | `ihub_semantic.asset_store` | The catalog's store. It can be deleted and read again |
| Definitions, reviews, questions to owners | `ihub_semantic.store` | The catalog's store, as before |
| A person's investigations: the question, the files by commit, the definitions by reference, the answer and its open points | `ihub_semantic.investigation.history` | Beside their conversations, with the same retention |
| What was sent to the model, what each read returned and what the model wrote on the way | `ihub_semantic.runlog` | The run record, with its retention. It has the investigation's id |

## From a sync to an answer

```mermaid
sequenceDiagram
    accTitle: From a sync to a cited answer
    accDescr: A developer syncs a repository. An analyst previews what a run would use, then runs it. The app checks each read and each citation.
    participant D as Developer
    participant P as Analyst
    participant A as App
    participant G as GitHub
    participant C as Catalog
    participant M as Chat model
    D->>A: Sync now
    A->>G: Which commit is the branch at?
    A->>G: The tree and the recognized files of that commit
    A->>A: Parse, then publish the snapshot whole or not at all
    P->>A: Preview: object, agent, skill, question
    A->>C: The object, what it rests on, its gaps
    A-->>P: Files, definitions, tools, exclusions, fingerprint
    P->>A: Run, with the fingerprint
    A->>A: Plan again, and refuse if something it uses changed
    A->>M: App rules, team files, definitions, question
    M-->>A: Read one more definition
    A->>A: Is it allowed, now, for this person?
    A->>C: Read the published definition
    A->>M: The definition, with its id
    M-->>A: Statements, each with the ids it rests on
    A->>A: Compare the ids with what was supplied or read
    A-->>P: The answer, open points, what was read
```

Planning is one function. The preview shows what it returns and the run sends what it returns, so the two cannot
differ. It asks no model and executes nothing a file names.

An answer is kept with the investigation, as a reply is kept with its conversation, and not only in the run record.
A deployment may keep no text in its run records, or drop it after some days, and a person can still open what they
were told. The files and definitions are kept by name: the text of a file is in Git at the commit named, and a
definition says whether it has changed since. A run record leaves out the summaries of a model's reasoning that
some providers write, which the records of the other agents keep.

What a person may see is worked out each time. When a repository is no longer open to them, their list still says
what they asked and when, and the rest is withheld.

## Limits

- At most three reads and two minutes a run (`INVESTIGATION_READS`, `INVESTIGATION_SECONDS`), beside the limits
  every run has. Every read the model asks for counts, also one that is refused. A definition the run already has
  is not read again.
- After 70% of its time a run reads no more, so that there is time left to answer.
- One press of Run runs once, however often its request arrives. A failure is an outcome of that press, and running
  again is a new one.
- A run reads published definitions only: no draft, no row, no source database. It writes nothing to the catalog.
- A statement is *verified* when each id it cites names something this run was given or read. That shows where the
  statement comes from. It does not prove that the statement follows from it, and the page says so.
- A sync is explicit. It reads one branch, bounded in files, bytes, requests and time, and a sync that fails
  leaves the snapshot before it in use.

## Turning it on and off

`IHUB_REPOSITORIES_FILE` turns it on. Removing the setting, or an entry of the file, takes effect with the next
request: the pages and routes refuse, and a run that is under way loses its reads. The new tables are additive,
so an older version of the app opens the same store and ignores them.

## Assumptions

- The people who may change the branch are trusted with what an agent says. Their files steer the wording of an
  answer. They cannot widen what a run reads.
- Everyone who can sign in may read every published definition, as today.
- Copilot's documentation is the reference for its files, as read on 2026-12-31. Where it is silent the app does not
  guess: it shows a diagnostic, and refuses what would change a run's scope.

## Tests

The story above is one test, `apps/catalog/tests/test_investigations.py`, on a stand-in for GitHub and a scripted
chat model. It asserts that a changed skill changes the request sent to the model, and that the earlier run still
names the earlier commit. Beside it, each part has tests of its own: Copilot's rules on files in memory, the client
against a stand-in that truncates, redirects, delays and refuses, concurrent and interrupted syncs, tool grants,
stale previews, revoked access, fabricated citations, and the pages in a browser. A scripted model cannot show
whether answers are good, so a small evaluation asks the configured model on request
(`python -m ihub_semantic.evaluate_investigations --llm`). `apps/catalog/tests/test_scale.py` holds the bounds of a
sync, of a run and of a person's list at the reference scale (D-41 to D-43 in [scale.md](scale.md)).

[Try it in five minutes](../apps/catalog/README.md#try-it-in-five-minutes-without-a-github-server) starts the licensing
sample with a team's files and no GitHub server.
