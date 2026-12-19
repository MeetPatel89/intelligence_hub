# Catalog application

`catalog_api.app:app` serves the HTTP API and built React UI. The `catalog`
console script provides `serve`, `login`, `check-source` and `load-sample`.
Run `uv run catalog --help` in the workspace to inspect the options.

The standard installation includes Azure SQL and Entra Python dependencies
through `ihub-semantic[azure-sql]`, matching the default blank Azure workspace.
Plain `uv sync --frozen` retains them. `catalog-app[azure-sql]` remains an alias
for existing installation commands. Install Microsoft ODBC Driver 18 (or 17) and
Azure CLI on the backend host, configure `.env` and run `uv run catalog login` for
CLI authentication. `CATALOG_AZURE_AUTH=browser` signs in through a Microsoft
browser window instead and does not need Azure CLI. Those host tools and the sign-in session are separate
from Python package installation.
[Connection setup](../../docs/azure_sql_workspace.md)

The blank workspace starts without opening a remote SQL connection so local
catalog history stays available during connection or sign-in failures. Technical
catalog retains source-loading errors in an alert with a **Retry connection**
action. Missing dependencies and expired CLI sign-in return recovery steps as
JSON errors. Database discovery failures return HTTP 503 with connection and
sign-in guidance, without raw driver details. A successful retry reloads tables.

The server reads the source schema in the background from startup, and again
every `CATALOG_DISCOVERY_REFRESH_S` seconds (600), into `source_schema.db` in the
data directory or the configured store. Startup never waits for it. While the first read runs, a request
that needs the schema returns HTTP 503 with `Retry-After: 5`, a `detail` such as
"The source schema is still being read (400 of 10,000 tables read)" and the
progress under `discovery`; search covers catalog definitions meanwhile. A source
that answers too slowly returns HTTP 504 saying so, not sign-in guidance.
`GET /api/status` reports `discovery`: its `state` (`empty`, `reading`, `ready`,
`partial` or `error`), tables `done` of `total` in the current pass, the saved
`tables`, `views` and `columns`, `skipped` tables, `error`, `refreshed_at` and
`seconds`. An editor's `POST /api/technical/refresh` starts a read now and returns
the same status. [Schema discovery and its settings](../../docs/scale.md#schema-discovery)

`uv run catalog check-source` checks the configured source of either kind. It
prints the connected database, user and login on Azure SQL (the file on SQLite)
under `columns` and `rows`, the schema's size under `scale` (tables, views,
columns and the widest table's columns, from one catalog statement) and the saved
snapshot's `discovery` status. `--discover` also reads the whole schema into
memory, printing progress to stderr, and reports that read under
`timed_discovery` with its seconds and slowest batch; the saved snapshot is left
as it is. Run it on a production database before changing
`CATALOG_DISCOVERY_BATCH` or `CATALOG_DISCOVERY_WORKERS`.

From the workspace root, run `npm --prefix apps/catalog/ui ci` and
`npm --prefix apps/catalog/ui run build` before serving the UI or building
the application wheel. Hatch includes the Vite output as `catalog_api/static`.
In a checkout the server also discovers the Vite build under `ui/dist`.

## React UI

The Catalog and Knowledge Studio share the shell, page layouts and components in
`ui/src/shell` and `ui/src/ui`. Compose new screens with `Page`, `PageHeader`,
`Card`, `DataTable` and `Field`. Use `Link` for routes, `Button` for actions
and `useDialogs()` for prompts and confirmations. Keep selects native and attach
field hints as descriptions with `aria-describedby`. Pick short lists (key fields,
answer columns, synonyms) with `Tokens` (`ui/src/ui/Tokens.tsx`): chips added from
a native select or by typing, reorderable by drag or Alt+arrow keys. An editor page
keeps one draft and one save bar for the whole object, so moving between its tabs
never loses an edit.

Verify / ask and the assistant panel are conversations built from `ui/src/chat`.
`Thread` is the one scrolling area: it follows new content only while the reader
is at the end and otherwise offers **Jump to latest**. `UserTurn` and
`AssistantTurn` are the two sides, `ChatError` shows a failed or stopped run
with **Retry**, and `Welcome` fills an empty thread. `Composer` is the message
box: it grows with its text, Enter sends, Shift+Enter starts a new line, and its
round button sends or, while a run works, stops it. `RichText` renders reply
text with paragraphs, lists, inline and fenced code, links, bold and emphasis;
there is no Markdown dependency, and anything else stays as written. A thread
can hold several answers, so give each repeated region (a result table, a
trace) its own accessible name.

**Datasets** lists the semantic datasets for the selected domain and change set.
Use **Technical catalog** to discover source tables and add them to a draft.
The page is a list and a detail pane: search and pick a table on the left, then
read its **Columns** (profile a column inline) or **Sample data** on the right.
The list is searched and paged on the server, so it stays small however large the
schema is. `GET /api/technical/tables?q=&offset=&limit=` returns one page of
`tables` (`limit` 50 by default, at most 200), each with `name`, `column_count`,
`row_count`, `row_count_estimated`, `dataset` and `draft`, plus the `total` that
match, the domain's `published_count` and `draft_count` over the whole schema, and
the source's `discovery` status. `q` matches table names first, then column names;
a table found by a column lists up to three `matched_columns`. Row counts are read
for the page's tables only. `GET /api/technical/tables/{name}` returns one table
with its columns, keys and the same fields, and the page loads it when a table is
selected. Until the first read of the schema finishes, the list holds the tables
read so far and the page shows the progress, refreshing every few seconds; before
any table is read the listing answers 503 with the progress. Sample rows are
queried only when that tab is opened. Publication status and the publish action
are scoped to the selected domain: a table that another domain publishes shows as
not published here and can be published again as this domain's own dataset
(`domain=`). With a change set selected (`cs=`), each row's `draft` flag marks a
dataset that exists only in that change set; the page shows it as a draft until
the change set merges.

Publishing a table carries over what the database declares. The table's primary
key becomes the dataset's key fields, so the **Model view** marks them `ID`. Each
foreign key between the new table and a table already published in the domain
becomes a relationship in the same change set, in either publish order. The
table that holds the key is the many side. The relationship is one-to-one when
the database declares the key columns unique (a unique constraint or unfiltered
unique index), or when they include that dataset's whole primary key. A
composite key becomes one relationship. `POST /api/technical/publish` returns the new relationship IDs in
`relationships`, and each proposal cites its constraint as evidence. Keys are
read once, at publish: editing or deleting a seeded key or relationship is never
undone by a later publish. Datasets published before this behavior keep their
relationships as they are.

The catalog keeps one relationship per set of matched fields. Dragging between
fields that a relationship already matches opens that relationship. Saving a new
relationship on those fields from the form updates the existing one, keeping its
name, so a person's cardinality replaces the detected one. A new relationship on
different fields gets a free name instead of overwriting one with the default
name. Validation reports two relationships on the same fields as an error, which
also covers YAML, import and assistant proposals.

The sidebar groups pages by layer. **Business** holds the domain and its
concepts. **Logical model** holds the **Model view**, **Datasets** and the list
pages for **Relationships**, **Metrics**, **Value mappings** and **Verified
queries** (`#/relationships/<name>` and so on). **Technical** holds the source
tables.

In **Domains & concepts**, **Default field for IDs in questions** chooses where
to look up an ID when the question leaves out its field name. The **ID pattern
(regular expression)** must match the whole ID for the default to apply. For
example, `\d{8}` matches `10000049` in “Fetch licenses for 10000049.” Enter one
example question per line. Saving to the change set skips blank lines.

The **Model view** is the main modelling surface. Drag between two fields to
relate their datasets. Edges use crow's-foot ends. The `from` side, which is the
many side in Apache Ossie, gets a fork. The other side gets a bar, or a circle
and a bar when unmatched rows are kept (`join_type: left_outer`). An edge leaves
each card on the side facing the other, in right-angled segments, and ends at
the first matched field's row, or at the card's header when that row is not
shown. Its name, cardinality and number of matched fields show only on hover
or selection. Selecting a relationship marks every field it matches on both
cards. A drop on a card's header instead of a field opens the relationship
form with the fields still to choose.

**Card detail** above the diagram sets how much each card shows. **Keys**, the
default, shows a dataset's ID and unique-key fields and the fields its
relationships match, then a **+ N more fields** row that opens that card alone.
A dataset with none of those shows its answer columns, or its first five
fields, and says *no ID field set*. **Compact** shows only names and counts.
**All** shows every field. Cards from other domains are compact unless **All**
is chosen. Metrics are listed under the dataset they measure, up to three, and
counted in one row beyond that. The choice and the **Legend** toggle are kept
in the browser (`<profile>.modelView` in `localStorage`) and never change the
shared layout. When more detail makes a card taller than the layout allowed,
the cards below it move down on that person's screen only.

Selecting a dataset brings it, its relationships and the datasets they reach
forward, and the rest of the diagram steps back. **Focus on selection** shows
only that dataset and the datasets it relates to, arranged on their own; select
a neighbour and focus again to move through the model. A domain whose diagram
holds more than 60 datasets opens focused on its most connected dataset, and
**Show all** returns to the whole diagram. The choice is kept per domain in the
browser. Moves in a focused diagram are not saved, and **Auto-layout** waits
for **Show all**. **Find in diagram** matches dataset and field names. Enter
goes to the next match and Shift+Enter to the previous one. A match outside the
focus moves the focus there, and a field match opens its card at that field.
The minimap in the corner colours datasets by status and can be dragged to
pan. Diagram positions are presentation only, stored per domain outside the
semantic objects (`GET` and `PUT /api/layout/{domain}`). Moving a card saves the
position of every card shown, so the cards nobody moved stay where everyone
sees them. Viewers can rearrange the diagram, but their changes are not saved.
Saving an edit keeps the zoom and position of the diagram.

Cards without a saved position get a default layout computed from the data
(`ui/src/pages/model/layout.ts`, using dagre). Related datasets are laid out
left to right, the many side of each relationship on the left. A column taller
than the group around it wraps into several. Unrelated datasets are packed into
a grid below. A dataset added to a saved layout goes beside a related dataset,
or below the saved cards when it has none. Cards have a fixed width and fixed
row heights (`--card-*` in `tokens.css`), so the layout is the same for everyone.
**Auto-layout** arranges every card shown. Editors confirm first, because the
layout is shared, and can undo it from the message that follows. Positions of
datasets the diagram does not show are kept.

Selecting a node or edge, or a row on a list page, opens `ObjectPanel` with
**Properties**, **YAML** and **JSON** views. **Properties** is the object's editor:
metrics, verified queries and concepts use the definition form, relationships the
relationship form and value mappings their code table. Under the code table a
value mapping lists the fields that use it (**Used by**), and **Attach to a
field** sets it as the value mapping of a field that has none; a mapping takes
part in answering only through the fields that use it, and validation warns
about one that no field uses and about a word that names two of its labels.
Changed SQL, question or
dialect on a verified query still goes through Knowledge Studio analysis. Viewers
see a read-only summary. **+ Metric**, **+ Value mapping** and **+ Relationship**
on the list pages create the object in place, and `#/values?new=1` opens the value
mapping flow from other pages. The text views show exactly what
`catalog export` writes. Every code surface uses the one `CodeEditor`
(`ui/src/ui/CodeEditor.tsx`, CodeMirror 6), which is loaded on first use.
As you type, `POST /api/yaml/validate` dry-runs the edit and returns parse
errors and model issues with line numbers, plus the changes it would make.
Nothing is proposed. **Save as proposals** sends the text to `PUT /api/yaml`.
`POST /api/yaml/render` returns the canonical text for an unsaved body.
Change-set review shows each object's published and draft text side by side,
since `GET /api/changesets/{id}` returns `before` and `after` with each
`yaml_diff` entry.

Deleting is a proposal like any edit, so it takes effect only when a reviewer
publishes, and `element_history` keeps every version. **Delete …** appears on a
dataset page, on the domain page, in the panel of a metric, value
mapping, verified query or concept, and in the relationship form. One dialog
(`ui/src/DeleteObject.tsx`) lists what goes with the object and what still uses
it, from `GET /api/removal?kind=&id=&cs=`. `POST /api/remove {cs_id, kind,
element_id}` proposes the deletion: a domain goes with everything in it (and
waits for a reviewer to accept), a dataset with the relationships that join it,
anything else alone. A domain with an unfinished Knowledge Studio session cannot
be deleted, since the session would recreate it. The Change sets page lists
published deletions from `GET /api/deleted` with **Restore**, which calls `POST
/api/restore {cs_id, kind, element_id}` to propose the object as it was just
before, with what was deleted with it.

### Checks and tests

Pages never run the whole model's data checks or tests. `GET /api/health`,
`GET /api/validate` and `GET /api/changesets/{id}` return structural validation
with the results kept for each data check and test, and a `checks` summary:
`total`, `pending` (checks with no result yet, the first 50 named in
`pending_refs`), and when the `oldest` and `newest` results were checked. A
result is kept under a digest of the definitions it read and of the saved
fingerprints of the tables behind them, so it is reused until one of those
changes, and it describes the data when it ran. `GET /api/validate` answers
`{issues, issue_counts, offset, limit, checks}`: a page of issues, errors first,
then warnings, then notes, 100 unless `limit` (at most 500) says otherwise, with
`offset` for the pages after and `level` to keep one level. `issue_counts` has
the number at each level, their `total` and how many are `matching`, so a page
says what it leaves out. A change set review carries the first page as
`validation` with `validation_counts`, and a refused publish the first 100
`errors` with `error_count`. With `ref=dataset:name` the answer covers that
element and runs its uncached data checks while they fit in
`CATALOG_IMPLICIT_CHECKS` source statements (8), the element's own first.
Structural validation is kept until the model's content or the saved schema
changes, so repeated page loads do not walk the model again. `GET /api/examples?cs=&domain=&dataset=` returns
the kept result of each test, `pending` when there is none.

**Run checks** (`POST /api/checks/run {cs_id, ref, domain}`) and **Run tests**
(`POST /api/examples/run {cs_id, domain, dataset}`) run checks again on request,
streaming each as a progress step when asked for `text/event-stream`. They run
checks with no result first, then refresh the oldest, and start none after
`CATALOG_CHECK_BUDGET_S` (120 s); what is left stays pending until the next run.
On a change set, `{cs_id, affected: true}` runs only the checks the change
affects. Change set review lists those as `checks.required` and the ones still
without a result as `checks.required_pending`; an impact row whose result is not
kept is `pending`. Publishing runs the affected checks first within the same
budget. Errors, failing tests, or checks left unfinished (`pending_checks`)
return 400 unless the reviewer gives a waiver. `POST /api/admin/reset` forgets
kept results along with the demo data. On a workspace of your own it copies the
catalog, run and conversation files aside first, and it answers 409 when the
app's state is in PostgreSQL or Azure SQL, where a reset is typed with the
schema's name (`catalog serve --reset --reset-store <schema>`).

The lists that grow with use come a page at a time: `GET /api/changesets`,
`/api/questions`, `/api/corrections`, `/api/decisions`, `/api/history/{kind}/{id}`
and `/api/versions` return `{items, next, total}`, newest first, 50 items unless
`limit` (at most 200) says otherwise. Pass `next` back as `cursor` for the page
after; `total` counts everything the filters match. Filters run on the server:
`status` and `exclude` (comma-separated) for change sets; `status`, `role` and
`about` for questions; `status`, `open`, `reported_by` and `acknowledged` for
problem reports; `element` for decisions. `about` and `element` match an element
and what is nested under it. The pages show **Show more** with the count shown
of the total. A listed problem report carries the wording of its steps, not the
whole recorded answer.

The model is read as an index, never whole. `GET /api/model?cs=` lists every
element of the published model or of a change set's draft, but a dataset comes
without its `fields` and a value mapping without its `values`. `summary` gives
their counts (`field_count`, `value_count`), a dataset's `value_mappings`, a
mapping's `first_values`, and a `digest` that names the whole element together
with what is certified and drafted inside it. `certifications` and `drafted`
cover elements; a field's state comes with its dataset.

| Request | Returns |
| --- | --- |
| `GET /api/model/{kind}/{id}?cs=` | One element whole: `body`, `digest`, and the `certifications` and `drafted` references of the element and what is nested in it. A value mapping also has `used_by`: the first 20 `fields` that use it (`ref`, `dataset`, `field`, `label`) and their `total`. 404 when the model has none |
| `POST /api/model/cards` with `cs_id` and up to 200 `datasets` | What the Model view draws on each card: every field of a dataset of up to 12, else its key fields, the fields relationships match, its answer columns and its first five |
| `GET /api/model/search?q=&cs=&domain=&kinds=&limit=` | Up to `limit` (10, at most 50) matches as `{ref, kind, label}`, and `more` when the limit cut the list. `kinds` is a comma-separated subset of `dataset`, `field`, `relationship`, `metric`, `value_mapping` and `value`; `related=true` adds the datasets a domain's relationships reach; `dataset=` keeps to one dataset's fields; `prefer=` lists a domain's first. With no `q` it returns the first of each kind, for a picker |
| `POST /api/model/certifications` with up to 200 `refs` | The certification state of those references, fields included |

`POST /api/edit` refuses a dataset sent without `fields`, or a value mapping
without `values`, as `after` or `base` (422), so an index entry can never be
saved in place of the element. Knowledge Studio's pending model is read the same
way: `GET /api/studio/sessions/{id}/model` is its index and
`GET /api/studio/sessions/{id}/model/{kind}/{element}` one element whole.

In the UI, `useApp().model` is the index. Read `fieldCount(model, dataset)` and
`valueCount(model, mapping)` for counts, and `useWhole(kind, id)` (`state.tsx`)
wherever fields or values are shown or edited: it returns `undefined` while the
element is read, `null` when the model has none, and keeps the body it read
while a changed one arrives. Whole elements are kept by `digest`, so one is
asked for again only when its content, certification or draft state changed.
`edit()` sends the whole element as `base`. Search the model with
`useModelSearch` (`search.ts`), and choose from a list that grows with the
model (datasets, a domain's fields, value mappings, a concept's bindings) with
`ModelPicker`. It lists what is chosen and the first 30 matches; while
everything fits it is a plain select, and once the server reports more it shows
a box that narrows the list by name. `prefer=` lists one domain's datasets and
value mappings first.

No list draws every element. A list page (`Datasets`, the object pages, a
domain's value mappings) uses `useWindow`, `ListFilter` and `ListMore` from
`lists.tsx`: 50 rows, **Show more** for the next 50, a filter over the whole
list once it is longer than one window, and the selected row kept in view. The
sidebar names a domain's first 20 datasets and the one that is open, then links
to the Datasets page for the rest.

**Abandon…** on an open change set asks for an optional reason and calls `POST
/api/changesets/{id}/abandon {reason}`. Abandoned, superseded and cancelled change
sets are kept but drop out of the lists until **Show abandoned** is ticked.
`POST /api/changesets/{id}/reopen` brings one back. Both are recorded in the change
set's `reviews` log with `decision: "abandon" | "reopen"`. `PATCH
/api/changesets/{id}` changes only the title and description. The `remover`
dependency in `catalog_api/auth.py` decides who may delete, restore, abandon and
reopen. It allows every editor today; narrow it there for production.

A dataset page has one meta line (row meaning, source, domain) and the tabs
**Overview**, **Fields**, **Relationships**, **Values**, **Checks** and **Code**.
**Overview** shows a readiness line, the meaning, the **Grain**, the rows included,
the answer columns and the source. **Grain** is what one row is plus the key fields,
checked against the unsaved draft as they are picked. When key values repeat it shows
the most repeated ones and the fix that fits: identical copies can be counted once in
place, while rows that differ need a key field that tells them apart or a dataset
with one row per combination. The verdict names the fields the repeated rows differ in,
and offers to add the one that completes the key.
`POST /api/technical/key_check {dataset | body+kind, fields, cs_id}` returns the
dataset's `rows` and `source_rows` (before de-duplication), the distinct key values and
how many repeat, `identical` (distinct rows across every field), `examples` and
`differences` (`{field, groups, completes}` for each other field the repeated rows differ in). It and
`POST /api/technical/profile` read the first `CATALOG_CHECK_MAX_ROWS` rows and return `rows_limit` and
`truncated`; the pages then say the figures cover the first rows only. **Fields** is a
searchable list beside the selected field: its definition, its values in the data as a
ranked list with each value's share of rows (`POST /api/technical/profile` takes `top`
up to 200 and an unsaved `body`), and its value mapping. A field without a data type
shows its source column's type and is saved with it;
`GET /api/technical/tables/{name}/columns` returns a table's columns with `type` and
`datatype` from metadata alone, without counting rows. **Create from this field's values** makes a value mapping whose codes
are the field's values, keeps their types, and attaches it in the draft. **Values**
shows every mapped field with rows per code and the codes the mapping misses.

When the source repeats rows and the business counts each combination once, the
grain check offers **Count identical rows once** (`distinct: true`) or **New dataset,
one row per combination…**. **New dataset of distinct rows** in the page header opens
the same form to create a second dataset over the same table from picked fields,
without writing SQL. When the picked fields repeat in the original dataset, the form
also updates that dataset, which otherwise keeps claiming the same grain: it suggests a
new name ("… (records)"), what one of its rows is, a key that is unique for those rows
(the picked fields plus the field that completes them) and a line in its description
pointing to the new dataset for counting. It also adds a many-to-one relationship
from the original to the new dataset on the picked fields. The new dataset, the update
and the relationship land in the same change set; the update can be switched off.

A dataset reads one table or view. **+ Dataset** on the Datasets page opens
Knowledge Studio's source picker. SQL that reads several tables is saved as a
verified query, or published as a database view that a dataset then reads.
The dataset Overview, the field panel and the verified query editor each have
an **AI context** box for instructions agents read when they find, choose and
explain the object; the verified query editor also edits its label and
description. None of these edits revokes an approval.

Knowledge Studio's **Published knowledge** counts come from the published
catalog only. With a change set selected, `GET /api/studio?cs_id=` also returns
`pending`, the objects the change set adds in the domain, and the page notes
them below the counts.

Use the semantic tokens in `ui/src/styles/tokens.css` for colors, font sizes,
font weights, spacing and radii. Put common component styles in `components.css`, workspace
layout in `layout.css` and catalog-specific styles in `features.css`. The
build rejects hex colors, color functions such as `rgb()`, numeric font weights
and pixel font sizes in other source stylesheets.
Run the same check on its own with `npm --prefix apps/catalog/ui run check:styles`.

### Questions for an owner

A question routed to a role is shown as one card (`QuestionCard` in
`ui/src/components.tsx`) on **Home** under **Needs your attention** and, more
compactly, beside the element it is about. The card is written for a reader
who did not see the conversation that raised it:

| Part | Field of the question | Shown as |
|---|---|---|
| The question in one sentence | `text` | The card's heading |
| Why it is asked and what depends on it | `background` | **Background** |
| Measured facts, one per item | `evidence` | **What was found** |
| The changes that wait on the answer | `proposal_ids`, `proposal_total`, `change_set_id` | **Proposed changes that wait on this answer**, each with **Accept** and **Reject…** for the role that confirms it |
| The answers and what each leads to | `options`: text or `{label, effect}` | Buttons that fill **Your answer** |
| Table and column names, join conditions | `technical` | **Technical detail**, closed until opened |

`POST /api/questions` takes the same fields, with `proposals` (at most 20 IDs
of the question's change set) for the changes that wait on it. The modeling
assistant fills them through its `ask_owner` tool and links the proposals of
the same turn itself. `GET /api/questions` returns the first 20 linked
proposal IDs and their total with each question, never the proposals. A card
reads its own from `GET /api/questions/{id}/proposals`: those 20 as review
words them, without the bodies they change, each with whether its change set
is still `open`. Only the first three cards of a list read them at once; the
rest read theirs when opened, so a long list never loads a change set. Inside
a card a proposal's evidence is folded, and a role that cannot accept it reads
who decides instead of a disabled button. A question asked before briefs
existed reads as before, with its old evidence list under **What was found**.

### Brand

The UI follows MetLife's public web styling, measured from www.metlife.com.
Text is navy `--text` on the warm off-white `--bg`. Use `--brand` for primary
buttons, selected tabs and the active navigation marker. Use `--accent` for
links only: links take a lighter blue so they stay distinct from navy body
text. The layout is a quiet workspace: colour marks a status or the primary
action and nothing else. A default button is a 1px `--border-strong` line on
white with navy text, and only the primary button is filled. Cards are a
hairline without a shadow, a table's header row is unfilled, and an empty
state is centred text with an optional icon and action (`EmptyState`). The
header is one row: each control carries its label inside it ("Domain",
"Change set"), the change set group is tinted while a draft is active, and
the persona shows an avatar of initials. The sidebar marks the open page with
a soft fill. Pages build from `StatTile`, `LinkCard`, `Avatar` and
`Tabs segmented` in `ui/index.tsx`. Keyboard focus shows a 3px `--focus` ring.
The conversation message box is the exception: it is focused whenever someone
types, so it shows a 2px `--brand` edge instead. Conversations add
`--radius-xl` for the message box and the user's bubble, `--shadow-sm` under
the message box and `--accent-border`, the hairline around the `--accent-soft`
bubble.

Inter is bundled from the `@fontsource-variable/inter` package, so the UI
requests no external fonts. MetLife's IvyPresto heading face is licensed and is
not used. The header shows the product name until the approved logo is added.
Place the brand team's SVG at `ui/src/assets/metlife-logo.svg` and rebuild: the
header then shows the logo, a divider and the product name. Do not copy the
raster logo from metlife.com.

Six values deliberately depart from metlife.com:

- Controls stay 32 pixels tall, where metlife.com uses 48, so dense tables
  still fit.
- Controls have a 6 pixel radius and cards 10, where metlife.com uses pills.
- Default buttons are a hairline, where metlife.com uses a 2 pixel navy
  outline that fills on hover.
- Input borders use `--border-control` because MetLife's light grey border
  falls below 3:1 contrast.
- Success text uses a darker green that reaches 4.5:1 contrast on its tint.
- metlife.com has no warning amber, so the existing amber is kept.

Keep those contrast limits when you change a token. The browser suite runs axe
color-contrast checks on every route.

After building, run `npm --prefix apps/catalog/ui run test:studio`. Playwright
starts a disposable Studio demo catalog. The shell suite checks route layout
and text contrast at 1440 and 390 pixels and writes route screenshots under
`ihub-studio-browser-results` in the system temporary directory. The Model
view suite (`e2e/model-scale.spec.ts`) seeds a 120-dataset domain through
`/api/edit` (`e2e/largeModel.ts`). To look at that domain by hand, start a
catalog and run
`SEED_URL=http://127.0.0.1:8000 npx playwright test -g "seed a large model"`
from `apps/catalog/ui`. Then select the domain `scale` and the change set the
test prints.

## Workspace configuration

Set `CATALOG_HOME` to the deployment directory for the application's `.env`
and default `data/` directory. Editable installs default to the workspace
root and standalone installs default to the working directory.
`CATALOG_DATA_DIR` overrides the data location. Exported settings take
precedence over values in `.env`. See the repository README for SQL
credentials, available profiles and the authoring workflow.

The app is built for a source of 10,000 tables and 150,000 columns, tables of
100M+ rows and a catalog of 500 datasets ([Designing for production
scale](../../docs/scale.md)). These settings bound its work against the source. A
value outside its range stops the server at startup.

| Setting | Default | What it bounds |
| --- | ---: | --- |
| `CATALOG_QUERY_TIMEOUT_S` | 5 | One request-path source statement, 0.5 to 60 s |
| `CATALOG_ANSWER_ROWS` | 200 | Rows an answer returns when its plan names no limit, 1 to 50,000 and at most `CATALOG_ANSWER_MAX_ROWS` |
| `CATALOG_ANSWER_MAX_ROWS` | 50,000 | Most rows a plan may ask for, 1 to 50,000. An answer is one statement and one response, so 50,000 is the most a source read returns |
| `CATALOG_DISCOVERY_BATCH` | 200 | Tables per schema reflection statement, 1 to 400 |
| `CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S` | 30 | One discovery statement, 1 to 600 s |
| `CATALOG_DISCOVERY_WORKERS` | 1 | Connections reading discovery batches at once, 1 to 16 |
| `CATALOG_DISCOVERY_BUDGET_S` | 1800 | One discovery pass, which then stops and resumes later |
| `CATALOG_DISCOVERY_REFRESH_S` | 600 | How often the server rereads what changed, 10 s to a day |
| `CATALOG_CHECK_MAX_ROWS` | 1,000,000 | Rows of a dataset one data check reads, 1,000 to 100,000,000 |
| `CATALOG_CHECK_BUDGET_S` | 120 | One run of checks, publish's affected checks and a Studio comparison, 5 s to an hour |
| `CATALOG_IMPLICIT_CHECKS` | 8 | Source statements a page about one element spends on its checks, 0 to 50 |
| `CATALOG_SEARCH_MEMORY_MB` | 256 | Memory one server process may use to answer word searches without asking the store, 0 (none) to 65,536 MB |

### Where the app keeps its state

The app keeps four stores of its own: the catalog (the model, change sets,
reviews and Knowledge Studio sessions), the recorded runs, the conversations,
and the source schema as discovery last read it with the kept check results.
By default each is a SQLite file under the data directory. All four can
instead be tables in one schema of a PostgreSQL or Azure SQL database, which
several app instances can share. The word index that search finds cards by is
kept in the same place, with the database's own full-text features: an FTS5
file (`search.db`), a `tsvector` with a GIN index, or a full-text index. It is
made from the catalog and the source schema, so it is never copied and is
written again whenever it is emptied. A running server reads that index into
its own memory when it starts and answers searches from there, so a search
sends the store nothing; the store's index is what lasts and what the
instances share ([Additional providers and
retrieval](#additional-providers-and-retrieval) says what that costs and how
to turn it off). This is the app's own state, never the source
the catalog describes, and it may be a different server from the source.

| Setting | Meaning |
| --- | --- |
| `CATALOG_STORE` | `sqlite` (the default), `postgresql` or `azure-sql` |
| `CATALOG_STORE_DSN` | PostgreSQL: a URI, `postgresql://user:password@host:5432/database`. Azure SQL: an ODBC connection string |
| `CATALOG_STORE_SCHEMA` | The schema that holds the tables, `ihub` unless set. It is created when missing |
| `CATALOG_STORE_AZURE_AUTH` | `dsn` (the default: the connection string signs in), `cli` or `browser`, as for the source |
| `CATALOG_STORE_AZURE_SERVER`, `CATALOG_STORE_AZURE_DATABASE` | The server and database, with `cli` or `browser` sign-in |

The account needs to create a schema, tables, indexes, triggers and, on
PostgreSQL, a function, the first time; after that it reads and writes rows. On
SQL Server the database must allow snapshot isolation, which Azure SQL does
and a SQL Server instance does not until an administrator runs
`ALTER DATABASE [name] SET ALLOW_SNAPSHOT_ISOLATION ON`. Word search on SQL
Server needs Full-Text Search, which Azure SQL has and a SQL Server instance
has when the feature is installed (`mssql-server-fts` on Linux), and the right
to create a full-text catalog (`GRANT CREATE FULLTEXT CATALOG`); the catalog is
named `<schema>_search`. On PostgreSQL nothing more is needed. When an
administrator has enabled `pg_trgm` the app uses it to find words spelt like a
misspelt one, and keeps a table of its own for that otherwise.
`catalog store check` says what is missing. The connection string
is never logged or shown: `GET /api/status` and `catalog store check` name
only the kind, schema, host and database. Embedding vectors and the Azure
sign-in record stay files under the data directory on every store.

```bash
uv run catalog store init     # create what the configured store lacks, the word index too; safe to repeat
uv run catalog store check    # connect and report each store's tables, layout and rows, and the word index
uv run catalog store copy --from data/blank
```

`catalog store copy --from <data directory>` moves a SQLite deployment to the
configured store. It reads `catalog.db`, `runs.db`, `conversations.db` and
`source_schema.db` from that directory and writes the same rows, with the
numbers the database gave them, so lists keep their order and the catalog keeps
its identity. Each store is copied in one transaction and then counted, and
the published model is read back and compared; a store that fails is left as
it was. It refuses a target store that already holds rows, and a catalog in
an older object format. The source files are only read. `--stores
catalog,conversations` copies some of them: recorded runs are the large one
and can be left behind.

To move an existing deployment: stop the app, run `catalog migrate` if the
catalog is in an older format, set the `CATALOG_STORE` settings, run
`catalog store copy --from` the data directory, and start the app. Keep the
data directory: the vectors are still read from it. `catalog migrate` works on
SQLite catalogs only, since older formats exist nowhere else.

Open **Knowledge Studio → Add queries** to preview SQL, inspect evidence, compare
variants or analyze a batch. **Create object** opens catalog forms directly. From a
finding, open the proposed object or one of its dependencies, save into the selected
change set and use **Return to findings** to continue reviewing. An unsaved form can
be closed without staging. The SQL comment on the first line supplies a question by
default. Session inputs persist on the server after analysis. The browser also retains
unfinished import rows and the last SQL editor contents. Existing `#/query` and
`#/query?mode=compare` links open the corresponding Studio views.

Use **Assistant** in the header to start a conversation anywhere in Studio,
including before entering SQL. The same conversation follows navigation and
stays in the current tab while you close or reopen the panel. The panel shows
the active query, object and change set when available. A reload, a persona
change or **New conversation** starts a fresh conversation. A run that fails
shows in the thread with **Retry**, which sends the same message again as the
same turn. The server keeps the conversation: see
[Conversations](#conversations).

`POST /api/assistant` and its context preview accept, for example,
`"workbench": {"sql": "SELECT COUNT(*) FROM permits", "dialect": "tsql", "question": "How many permits?"}`.
**Ask assistant** opens the panel with the finding's query as context. Nothing
is sent until you choose a suggestion such as *Explain this query* or send a
message. Requests can propose an extraction option for review. The backend includes
the current workbench SQL in model context and logs provider exceptions while
returning a short category and recovery advice to the panel.
[SQL evidence walkthrough](../../docs/azure_sql_workspace.md#discuss-a-workbench-finding)

While a turn runs, the panel shows what the assistant is doing: the current
step with its elapsed time, expandable into the steps taken so far, the notes
the model wrote beside its tool calls and, with `OPENAI_REASONING_SUMMARY`, its
reasoning summaries. The finished turn keeps a collapsed "Thought for 12s"
summary above its reply. **Stop** ends the turn before its next model or tool
call; proposals and owner questions already created stay for review. Verify /
ask shows the answer's stages the same way and keeps the summary above each
answer.

`POST /api/assistant` and `POST /api/ask` stream this progress as Server-Sent
Events when the request sends `Accept: text/event-stream`
(`catalog_api.streaming`): `progress` events with the payloads described in the
[semantic guide](../../packages/ihub-semantic/README.md#answering-a-question),
then one `result` event with the JSON body, or one `error` event with the
`status` and `detail` the JSON route would answer with. An answer asked for
with a summary sends a `partial` event first, the answer with its rows and
`summary: {"status": "pending"}`, and its `result` leaves `rows` out: lay the
result over the partial to get the body a JSON request returns
([Answer summaries](#answer-summaries)). Errors found before
the run starts, such as a role refusal, return as ordinary JSON errors. Other
requests get plain JSON. Closing the stream stops an assistant turn at its
next step; a call already in flight finishes first. Proxies in front of the
app must not buffer `text/event-stream` responses; the app sends
`X-Accel-Buffering: no` and `Cache-Control: no-store`.

### Answer summaries

With `summary: true`, `POST /api/ask` follows an answer that has rows with a
summary the chat model writes: a few sentences on what the rows show,
`highlights` with their figures, `context` the catalog gives (a definition, a
caveat, what a status means) and `follow_ups`, questions to ask next of this
dataset or one related to it. Verify / ask sends it with every question. The
table shows as soon as the answer arrives, the Summary section above it fills
in when the summary is written, and each question under **Ask next** is asked
when clicked.

The model is not sent the result. It is sent a profile of it (each column's
type, range, distinct count and most frequent values), what the catalog says
about the datasets the answer used, and may ask up to six typed queries of the
rows (`ihub_semantic.frames`: filter, group, count, sum, share, quantile),
whose outputs it sees, 50 rows each at most. A result of at most 30 rows that
fits in 2,000 bytes is sent whole. So aggregates and sample values of an
answer reach the provider: set `ANSWERING_SUMMARY=false` where they must not.

The answer's `summary` has `status` `ok`, or `failed`, `stopped` or `limit`
with a `reason`. A summary never costs the answer: a provider error, a run
limit or **Stop** leaves the table as it was sent. `basis` says what the
summary describes: the `rows` returned, whether they are all of them
(`complete`), the `total_rows` the source counted behind the answer's limit in
one more statement, and `profiled_rows` when a very large answer was read by
its first rows. There is no `summary` when it was not asked for, is turned
off, no chat model is configured, or the answer is an error, a choice of
suggestions or a request for inputs.

| Setting | Default | Meaning |
| --- | --- | --- |
| `ANSWERING_SUMMARY` | true | Whether an answer may be summarized by the chat model. `false` turns it off for every request. Any value other than true or false stops startup. |

## Model selection and startup

FastAPI's lifespan creates the services in `catalog_api.wiring.open_services`.
It shares one HTTP transport across the selected chat and embedding clients.
Request middleware binds the services to the current context, including the
thread where FastAPI runs synchronous endpoints. Shutdown closes the transport.
The offline path builds neither HTTP pools nor vector files.

| Setting | Behavior |
| --- | --- |
| `IHUB_CHAT_MODEL` | Selects a generation entry point and model. `openai:model` uses Responses and `anthropic:model` uses Messages. |
| `IHUB_EMBEDDING_MODEL` | Selects a separate embedder, e.g. `openai:deployment` or `metiq:model`. |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | API root, including the version path, and credential for OpenAI Responses or embeddings. The root defaults to `https://api.openai.com/v1`. |
| `OPENAI_REASONING_SUMMARY` | Optional `auto`, `concise` or `detailed`. Asks the model for reasoning summaries, shown while the assistant and the planner work. Leave unset for models without reasoning summaries; they reject the parameter. |
| `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` | Messages API root and credential. |
| `IHUB_TELEMETRY` | `noop` by default. `logging` emits one JSON line per model call on the Uvicorn error logger. |
| `IHUB_CAPTURE_CONTENT` | Blank or `true`: [agent runs](#agent-runs) keep their prompts, tool results and replies. `false` (`0`, `no`, `off`): runs keep steps, timings, tokens and tool names only. Logged telemetry includes request and response content only when this is explicitly `true`. Any other value stops startup. |
| `IHUB_RUN_RETENTION_DAYS` | Days a run keeps its content. Blank or `NEVER` keeps it for good. Any other value that is not a positive whole number stops startup. |
| `IHUB_RUN_RESULT_ROWS` | Rows of an answer its run keeps. Blank keeps every row the answer returned, a whole number keeps at most that many, `0` keeps none. Any other value stops startup. |
| `IHUB_MAX_CONCURRENCY`, `IHUB_HTTP_TIMEOUT` | Shared in-process call limit (8) and HTTP timeout in seconds (90). The request retry budget also bounds attempts. |
| `IHUB_HTTP_PROXY`, `IHUB_CA_BUNDLE` | Optional proxy URL and path to a trusted CA bundle. |

A named selector takes priority independently for chat and embeddings. For
a named OpenAI model, explicit
`OPENAI_*` settings take priority over legacy settings. With legacy selectors,
`LLM_MODEL` and `LLM_BASE_URL` select `openai:<model>` using Responses.
`EMBEDDING_MODEL` selects embeddings
with its own `EMBEDDING_BASE_URL` or the LLM base URL. The embedding key falls
back from `EMBEDDING_API_KEY` to `LLM_API_KEY`. This keeps independent chat
and embedding gateways working. Restart the application after changing settings.

With legacy model selection, the operation's legacy endpoint and key take
priority when set. `LLM_MODEL` requires `LLM_BASE_URL`, and `EMBEDDING_MODEL`
requires either `EMBEDDING_BASE_URL` or `LLM_BASE_URL`. Keeping all named and
legacy model selectors empty starts the offline catalog.

For OpenAI generation, set `IHUB_CHAT_MODEL=openai:<model>` and
`OPENAI_API_KEY`. The provider sends `POST /responses`. A custom
`OPENAI_BASE_URL` must serve that endpoint. A named selector can reuse
the legacy endpoint and key
when corresponding `OPENAI_*` settings are absent. Every OpenAI generation
endpoint configured through named or legacy settings must serve Responses.
[OpenAI provider details](../../packages/ihub-providers/README.md)

```bash
export IHUB_CHAT_MODEL=openai:your-chat-model
export OPENAI_API_KEY=...
# Optional embedding model on the same API root.
export IHUB_EMBEDDING_MODEL=openai:your-embedding-model
uv run catalog serve
```

For an OpenAI gateway, configure its Responses API root.

```bash
export IHUB_CHAT_MODEL=openai:your-chat-model
export OPENAI_BASE_URL=https://your-responses-gateway.example/v1
export OPENAI_API_KEY=...
uv run catalog serve
```

## Responses state and output

The `openai` generation codec sends `POST /responses` with `store: false`
and requests encrypted reasoning items. The assistant keeps each returned
message intact during its tool loop. Its `provider_data` holds the ordered
output items, including reasoning, message phases and function calls. Tool
results use the response's `call_id`. Output usage informs their retained-token estimate.
Enabling `IHUB_CAPTURE_CONTENT=true` includes these items in captured telemetry.
Recorded agent runs never store them. A run keeps only their size.
Later HTTP requests read the earlier turns as text from the server's
[conversation store](#conversations). Each request assembles
fresh catalog context and preserves complete output through its own tool loop.
With `OPENAI_REASONING_SUMMARY` set, requests add `reasoning.summary` and the
codec reads the summaries into `Message.reasoning` for display.

Set `IHUB_MODEL_PROFILES_FILE` to a JSON file keyed by the exact chat or embedding model ID to configure
its context window, output reserve, encoding, initial margin, native counting and prices. The default
input allowance is 32,768 tokens when the window is unknown. `ASSISTANT_INPUT_TOKEN_BUDGET` is an
optional ceiling. Restart the backend after changing settings.

A run shows a cost only when every model it used has prices in that file,
the embedder included; otherwise it shows **Unpriced**. Prices are USD per
million tokens under the exact configured model ID, and apply to calls made
after the restart, never to earlier runs.
[A priced example for OpenAI, Anthropic and MetIQ](../../docs/workspace.md#token-accounting-and-run-limits)

`GET /api/status` exposes the active counting method under `token_counting.chat` and
`token_counting.embedding` for configured clients. Editors can query `GET /api/usage` with
`group_by=feature|model|author|day` and an optional `domain`. The response contains `groups`
with cumulative execution, attempts, pricing coverage and errors, and `calibration` with sample
counts, factors and median/p95 absolute percentage error within the requested scope. A null price
indicates missing rates. On Home the usage summary follows the selected domain. In the assistant,
expand **What I looked at** to inspect estimates and reported usage per call, turn totals, and context reductions.
[All budget controls, pricing units and replay instructions](../../docs/workspace.md#token-accounting-and-run-limits)

The planner requests a JSON object through `text.format`. Function definitions
use `strict: false` to retain the existing optional and arbitrary-object tool
schemas. The accountant supplies the output limit for each generation request. Provider refusals and incomplete
responses enter the existing assistant error handling or planner fallback.
[Response parsing, errors and continuation](../../packages/ihub-providers/README.md#openai-conversation-state)

## Agent runs

Every turn of the modeling assistant, every answer from `POST /api/ask` and
every query Knowledge Studio interprets with the model is recorded as a run,
and so is each Studio validation, without an external observability service. The catalog
writes runs to its own SQLite file and serves them to developers and
reviewers. `ihub_semantic.runlog` records a run and
[the semantic guide](../../packages/ihub-semantic/README.md#recorded-runs)
describes what a record holds.

A run keeps:

- who asked, in which domain and change set, the conversation or Studio
  session it belongs to, the agent (`assistant`, `answering` or `studio`), and
  how it ended: `ok`, `unanswered` (an answer that was an error, a declined
  question, a list of suggestions or a request for inputs), `error`, `stopped` (by the
  person), `limit` (a run limit was reached), `running`, or `interrupted` (the
  server stopped under it);
- the question or message and the request settings;
- every step in order with its start, duration and status: context gathering
  with each section considered, its size and whether it went into the prompt;
  each model call; each tool with its arguments, its result, the SQL it ran
  and whether the model saw a shortened result; refused tool calls; each
  search with its scored results; each rejected plan and why the planner fell
  back; a declined question and the reason; each reduction of the context;
- each model call as sent: system prompt, messages, tools offered with their
  schemas, output limit, the reply, tool calls requested, reasoning summaries,
  finish reason, response ID, the model that served it, tokens, cost, attempts
  and bytes;
- the output: the reply with the proposals and owner questions it created, or
  the plan, routing, SQL, parameters, columns, row count and rows of an
  answer, or the observations Knowledge Studio kept from an interpretation,
  or the outcome of each verified query a validation checked;
- the run limits and prices in force, the context window's use, the catalog
  software version and whether the request was streamed.

The rows of an answer are content, like its prompts: the run keeps the rows
the person was shown, up to 2 MB, and past that the leading rows that fit.
`IHUB_RUN_RESULT_ROWS` lowers that number, and `0` keeps prompts without
rows. Developers and reviewers can read the rows of every run, including
answers to questions that viewers asked. A tool result the model saw is
stored, and can hold a few sample values. A provider's opaque continuation
state is never stored.

An answer's summary is part of its run: the steps Summarizing the result,
Counting the rows behind the limit, Writing the summary and Querying the
result, each query with its arguments and output, and the summary with the
answer's content. The run's facts keep only its status and how many queries
it asked. A conversation turn keeps none of it.

Knowledge Studio records one run for each query it interprets with the model:
the question, the SQL, the prompt and reply, each observation that was
discarded and why, a reply that did not fit the schema, and the searches
around the call. A validation is one run with a step for the checks against
the source, for each verified query with the statements it compared, and for
each held-out question. The runs of a session share its ID, so they list
together. A query analysed with interpretation off calls no model and is not
recorded. Search indexing, the assistant's context preview and extraction
compare are not agent work and are not runs; their tokens are in the usage
ledger on Home.

| Setting | Runs | Server logs with `IHUB_TELEMETRY=logging` |
| --- | --- | --- |
| `IHUB_CAPTURE_CONTENT` blank | Full content | No content |
| `IHUB_CAPTURE_CONTENT=true` | Full content | Content |
| `IHUB_CAPTURE_CONTENT=false` | Steps, timings, tokens, tool names, statuses | No content |

`IHUB_RUN_RETENTION_DAYS=30` removes a run's content 30 days after it
started. The run stays, as it would have been stored with capture off, so
totals and timings survive. The server prunes at startup and every hour.
Problem reports keep their own copy of the answer they were filed against,
which retention does not reach.

Runs live in `runs.db` beside `catalog.db`, or in their own tables of the
[configured store](#where-the-app-keeps-its-state), so the catalog's tables hold no
prompt or response text and `catalog migrate` does not carry runs. Resetting
the catalog clears them. Recording a run cannot fail it: a record that cannot
be written is logged and dropped.

### Conversations

Verify / ask and the modeling assistant keep each conversation on the server,
so a follow-up is read with what came before it. A request names its
conversation with `session` and its question-and-answer unit with `turn`, both
chosen by the page. The server stores the turn and reads the question with the
turns asked before it. Asking with the same `turn` again (Retry, or a
refinement on Verify / ask) replaces that turn and reads only the turns before
it. A request without `turn` works as before: `/api/ask` answers the question
on its own, and `/api/assistant` takes the whole conversation in `messages` and
stores nothing.

What a turn keeps, and what a follow-up is shown of it:

| Agent | A turn keeps | Never kept |
| --- | --- | --- |
| Answering (`/api/ask`) | The question, the typed query planned for it before any override, and its outcome: the row count, or that it failed, was declined or asked for a choice or inputs | Result rows, SQL, the override |
| Assistant (`/api/assistant`) | The message and the reply, including the reply of a turn that stopped at a limit or at the person's request. A turn that raised is kept as a question with no reply | Tool calls, tool results and provider reasoning |

A conversation is what the model is shown again, not the record of what an
agent did. That record is the turn's [run](#agent-runs), which keeps every step
of every turn: each tool call with its arguments and result, each model call
and the context it was given, including the steps of a turn that was stopped.
A stored turn names its run (`run_id`), so a conversation's turns lead to their
full traces. A follow-up is not shown the earlier turns' tool calls.

Three settings for each agent limit how much of a conversation is shown to the
model again. They limit size only: a long conversation is shortened, never
refused.

| Setting | Assistant | Answering | Meaning |
| --- | ---: | ---: | --- |
| `ASSISTANT_HISTORY_TURNS`, `ANSWERING_HISTORY_TURNS` | 3 | 5 | The latest turns shown whole. Up to six turns before them are shown as short excerpts and the rest are left out. 0 turns history off for that agent: nothing is stored and every request is read alone. At most 50. |
| `ASSISTANT_HISTORY_TURN_TOKENS`, `ANSWERING_HISTORY_TURN_TOKENS` | 1,500 | 400 | The most one turn counts for. A longer reply is cut at a word and says how much is shown. A plan is never cut part way: it is shown whole, then as one line naming what it used, then not at all. At least 64. |
| `ASSISTANT_HISTORY_TOKENS`, `ANSWERING_HISTORY_TOKENS` | 6,000 | 2,000 | The most the whole shown conversation counts for. Newer turns are kept before older ones. At least the turn budget. |

The conversation also never takes more than the request has room for after the
catalog context, so it cannot be the reason a request is too large. For the
planner, the datasets of the latest earlier plan are described in full ahead of
what the follow-up alone ranks, since "now by status" names no dataset. Approved
question wordings are still matched on the question alone, the rule-based
planner reads each question on its own and says so in its notes, and Verify /
ask continues only turns asked of the same domain.

An answer's `conversation` reports `sent`, `shortened`, `omitted`, `tokens`,
whether the plan `used` the earlier turns (the model says so) and whether this
turn was `stored`. A follow-up the model declines reports what it was shown
too. The run records the same counts and a **Conversation** step
with what was shown; the questions and plans are run content, never `meta`.
The stored turn keeps whether its plan used the earlier turns. `POST
/api/examples` takes the answer's `session` and `turn` and refuses with 400 to
propose a test from such a turn, because a test asks its question alone. A
request that sends only a question cannot be checked.
The assistant's context budget reports its turns under `history`.

Conversations live in `conversations.db` beside `runs.db`, or in the
configured store, each belonging to
the person and agent that started it: the same `session` from someone else is
another conversation. They are working state, not a log, so
`IHUB_CAPTURE_CONTENT=false` does not stop them; set an agent's turns to 0 for
that. `IHUB_CONVERSATION_RETENTION_DAYS` (30, or `NEVER`) deletes conversations
nobody has added to for that long, at startup and every hour. A conversation
keeps its latest 200 turns and 32,000 characters of each question and reply.
Resetting the catalog clears them. A conversation that cannot be read or
written costs the follow-up its context, never the answer. Reloading the page
starts a new conversation: the stored one is not shown again.
`ihub_semantic.conversation_store.ConversationStore` is the contract another
database implements, supplied as `ai.Services.conversations`.

Developers and reviewers read everyone's runs. Business owners and viewers
get 403.

- `GET /api/runs` lists runs newest first. Filter with `agent`
  (`assistant`, `answering`, `studio`), `status` (any status, or `failed` for error,
  limit and interrupted), `author`, `q` (text in the question or message),
  `session` and `period` (`1h`, `24h`, `7d`, `30d`); page with `offset` and
  `limit`. `stats` totals everything the filters match: runs, failed, median
  and 95th-percentile duration, tokens and cost.
- `GET /api/runs/{id}` returns one run: its facts, `meta` (the record without
  text, where each body is a reference with its size), `content` (the bodies,
  absent when not captured or pruned), the other runs of its conversation or
  Studio session,
  the problem reports filed against it and the current state of the proposals
  and questions it created.
- `GET /api/status` reports `observability.capture_content`,
  `observability.retention_days` and `observability.result_rows`.

**Agent runs** in the sidebar lists runs with totals and filters kept in the
address. Developers and reviewers can also choose **Inspect run** on an
assistant reply or an answer in **Verify / ask**. When an answer has a
**Trace**, the link is in its header, even when the trace is closed.

The activity above a reply counts main steps, excluding nested work,
**Thinking** and **Gathering context**. The **Timeline** tab counts every
recorded step. **Trace** and **Timeline** open in **Tree** view. Follow the
connecting lines to see which calls belong to a step. Use the chevron on a
parent to collapse or expand its branch. Switch to **Waterfall** to compare
steps against the same time axis. A bracket spans a parent's duration, which
already includes its children. For example, the model call under **Plan**
is part of planning time.

Select a step in **Timeline** to inspect it beside the tree or below it on
narrow screens. The address links to that step. Switching views keeps the
selection and the branches you folded. Captured inputs and outputs start
open and can be folded separately. Open **Metadata** for additional details
such as response IDs, retries and token counts. Copying a highlighted JSON
body preserves its original text.

**Overview** shows the input, environment, output and any retained result
rows. **Prompt** shows the system prompt, context, conversation and tools for
the selected model call. **Usage** groups input estimates, reported tokens,
execution totals and transport figures by call. **Raw** shows the stored
record with references to its content.

In a Knowledge Studio session, **Agent runs** in the header
lists the session's runs and a query's **Semantic observations** link to the
run that produced them. The pages are in `ui/src/pages/Runs.tsx` and
`ui/src/pages/runs`.

## Additional providers and retrieval

Install the proprietary plugin with `uv run --package catalog-app --extra metiq catalog serve`. Set the company gateway and credentials described in the
[ihub-metiq guide](../../packages/ihub-metiq/README.md). Optional packages are
discovered from installed wheel metadata.

Search finds cards by their words and, when an embedding model is configured,
by their meaning. The words are in the word index the store keeps
([Where the app keeps its state](#where-the-app-keeps-its-state)). Dense
retrieval stores one disposable collection per embedding endpoint and model
under the active profile's `vectors/` directory. Both are keyed by the text of
each card, so every domain, draft and published version shares them.
[How retrieval works](../../docs/retrieval.md) describes each stage of a
search and what decides which results reach a prompt.

The server indexes the catalog in the background from startup: the words
always, and the vectors when an embedding model is configured. It indexes the
published catalog, open change sets and source tables, re-checks shortly after
each catalog change, and re-reads the source schema every ten minutes.
Requests never wait for that work. While the first build runs, a search reads
up to 2,000 cards the word index lacks itself, and beyond that searches what
is indexed with a warning; it uses the vectors already stored and matches the
rest by words with a warning. A search writes at most 256 missing cards to the
word index and embeds at most 16 itself, such as a field just edited.
`GET /api/status` reports the index under `index`: `state`, `last_synced` and
`error`; `documents`, `indexed`, `pending` and `skipped` for the vectors, which
stay 0 without an embedding model; and `words` with its own `documents` and
`indexed`.

A server answers word searches from a copy of the word index in its own
memory. It reads the store's index when it starts, 2,000 texts a statement in
the background, and the store answers until that is done. What this instance
writes goes to the store and to its copy. What another instance writes is
read from the store when a search needs it, and otherwise within about five
seconds while searches arrive. The copy takes about 1.2 kB a text (22 MB for
a catalog of 500 datasets over 1,200 source tables) and at most
`CATALOG_SEARCH_MEMORY_MB`: past that the server drops it and searches the
store's index, as it does with the setting at 0. `words.memory` in
`GET /api/status` says which: `served_from` (`memory` or `store`), `state`
(`loading`, `serving`, `refused`, `failed` or `off`), the copy's `texts` and
`megabytes`, and a `note` when it is not used. Commands such as `catalog ask`
search the store's index directly.

The `catalog index` commands manage both indexes from the command line. They
also work while a server runs, which notices what was removed and writes it
again. Without an embedding model they keep the word index alone.

```bash
uv run catalog index status          # coverage, without writing or embedding anything
uv run catalog index rebuild         # index and embed what is missing, remove what nothing uses
uv run catalog index reset           # empty the word index, delete vectors/ and rebuild (--no-rebuild only deletes)
```

`reset` also removes collection files from the earlier per-scope layout.
Existing catalog databases continue to hold authoring history. Any old
`retrieval_embeddings` table is ignored and can remain in place. The catalog
never needs that table to rebuild its index.

## Knowledge Studio

Open `/#/studio` to import queries, review a session or inspect published
definitions. `/api/studio` serves the authoring APIs. **Add queries** uploads
a CSV with the columns `query`, `label` and `description` (the business
question) and an optional `ai_context`; headers match without regard to case,
and `sql` and `question` are accepted for `query` and `description`. A CSV
missing a required column is rejected by name. JSON lists with the same keys
and single `.sql` files are also accepted, up to 64 queries and 2 MB a file.
`GET /api/studio/template.csv` serves the template, and
`samples/producer_licensing/studio_queries.csv` is a worked example
(`uploads.py` owns the format).

`POST /api/ask` answers a question (see the
[semantic guide](../../packages/ihub-semantic/README.md#answering-a-question)).
`summary: true` asks for a written summary after it ([Answer summaries](#answer-summaries)).
An exact approved wording runs its verified query; close ones return
`suggestions`, run with `verified_query` or declined with `route: "catalog"`;
other questions go to the dataset retrieval ranks best. `planner` is `auto`
(the chat model when one with JSON output is configured), `llm` or `rules`;
only developers and reviewers can choose. In a change set, developers and
reviewers can run draft verified queries, which answer with `approved: false`.
A question nothing in the domain answers is declined, not guessed at: the
answer has `unanswerable: true`, an `error` that names the domain's datasets
and `examples`, the domain's example questions. The model planner declines by
its own judgement, and the rules planner when no catalog text matched, the
question names no dataset and it found no identifier, stored value or date to
filter by. In a typed `query`, a key sent as `null` is read as left out when
the key is optional, and a query that does not fit the schema is refused with
each field at fault.
`trace: true` from a developer or reviewer adds a trace of the answer's steps,
retrieval candidates, planner context and usage. Every answer carries the
`run_id` of its [recorded run](#agent-runs), and `session` names the
conversation the question belongs to, with `turn` naming the question within it. **Verify / ask** shows the
suggestions as "Did you mean…", offers the example questions under a declined
question, marks draft answers "Unapproved draft", states
how each answer was routed, and gives developers and reviewers the planner
choice and the trace panel. The page is a conversation: each question and its
answer stay on screen until **New conversation**, a reload, or a change of
persona or domain. A question is read with the conversation's earlier turns,
so a follow-up such as "now by status" continues the answer before it: see
[Conversations](#conversations). An answer says when its plan depends on
earlier turns, and such an answer cannot be saved as a test, because a test is
one question that stands on its own: the button is disabled and the server
refuses the turn. Choosing a suggestion, giving a query's
inputs, grouping and a session override ask the same turn again and replace
that answer in place; an override applies to that answer only and is not
carried into a follow-up. **Stop** cancels a running question,
and a failed one shows in its turn with **Retry**. For an existing local
read-only SQLite source, set `CATALOG_PROFILE=local`, `CATALOG_SOURCE=sqlite`
and `CATALOG_SQLITE_PATH` to the source file. Each resolved source path has
a separate catalog in the configured data directory. The local adapter accepts
the configured source schema alias for T-SQL imports.

For a deployment behind an authenticating gateway, select
`CATALOG_IDENTITY_MODE=trusted_proxy` and configure `CATALOG_GATEWAY_KEY`
on the gateway and application server. The gateway owns the three trusted
headers. The default demo mode retains persona switching.
[Workflow, endpoint contracts and deployment assumptions](../../docs/knowledge_studio.md)
