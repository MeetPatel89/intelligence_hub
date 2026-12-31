# Catalog application

`catalog_api.app:app` serves the HTTP API and built React UI. The `catalog`
console script provides `serve`, `login`, `check-source` and `load-sample`.
Run `uv run catalog --help` in the workspace to inspect the options.

`catalog serve` listens on `127.0.0.1:8000`, this machine only. `--host` and
`--port` change that: a container starts it with `--host 0.0.0.0`. Persona
sign-in (`CATALOG_IDENTITY_MODE=demo`, the default) trusts whoever sends a
request, so a start beyond this machine in that mode says on stderr that
anyone who reaches the port can act in any role. Two routes outside `/api`
are for whatever runs the server (a container engine, an orchestrator) and
take no identity. `GET /healthz` answers `{"status": "ok"}` while the process
is up, and reads nothing. `GET /readyz` answers `{"status": "ready"}` when the
app's own store answers one small read, and 503 with `{"status":
"unavailable"}` otherwise, the reason going to the server log only. Neither
asks the source: a workspace serves its catalog while the source is
unreachable, which `GET /api/status` reports. Answered probes are left out of
the access log; a failing one is logged.

The standard installation includes Azure SQL and Entra Python dependencies
through `ihub-semantic[azure-sql]`, matching the default blank Azure workspace.
Plain `uv sync --frozen` retains them. `catalog-app[azure-sql]` remains an alias
for existing installation commands, and `catalog-app[odbc-driver]` is Microsoft's wheel of
the driver's files, which is how [the image](../../docs/workspace.md#where-a-build-fetches-from)
gets the driver. In a checkout, install Microsoft ODBC Driver 18 (or 17) and
Azure CLI on the backend host, configure `.env` and run `uv run catalog login` for
CLI authentication. `CATALOG_AZURE_AUTH=browser` signs in through a Microsoft
browser window instead and does not need Azure CLI. Those host tools and the sign-in session are separate
from Python package installation. With nobody to sign in, as in a container, the app signs in as itself:
`service-principal` outside Azure, proved to Microsoft Entra by a client secret or by a certificate and its
private key, and `managed-identity` on an Azure resource, which keeps no credential. `catalog serve` does
not start on settings of either that cannot work, and `catalog check-source` shows how the app signed in.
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

Ask and the assistant panel are conversations built from `ui/src/chat`.
`Thread` is the one scrolling area: it follows new content only while the reader
is at the end and otherwise offers **Jump to latest**. `UserTurn` and
`AssistantTurn` are the two sides, `ChatError` shows a failed or stopped run
with **Retry**, and `Welcome` fills an empty thread. `Composer` is the message
box: it grows with its text, Enter sends, Shift+Enter starts a new line, and its
round button sends or, while a run works, stops it. `RichText` renders reply
text with paragraphs, lists, inline and fenced code, links, bold and emphasis;
there is no Markdown dependency, and anything else stays as written. A thread
can hold several answers, so give each repeated region (a result table, a
trace) its own accessible name. A page that keeps earlier conversations puts
them beside the thread with `ChatLayout`: `ConversationList` is the rail (a
new chat, a search, and the conversations under the day each was last added
to), and `ChatHeader` names the conversation on the page and holds the button
that folds the rail away. The layout measures the page, not the window: under
880 pixels, which a phone and an open side panel both make it, the rail is a
drawer over the conversation that keeps the keyboard until Escape closes it.
`ui/Menu` is the menu behind a row's or the header's **…** button.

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

Tick tables to create several datasets at once. Every table without a
dataset in the domain has a checkbox. Ticks survive searching and paging, Shift
ticks a range, and **Select all** (**Select all that match** under a search)
ticks every such table on every page, as many as the catalog has room for:
`GET /api/technical/table-names?q=&domain=&cs=` returns their `names`, the
`total` that match and the `room` left under `CATALOG_DICTIONARY_MAX_DATASETS`,
read from the saved schema's names alone. **Create N datasets** opens a
dialog that first asks the server what that would do and writes nothing
(`POST /api/technical/datasets/check`): the datasets, fields and relationships
it would create, the tables it skips because the domain already has a dataset
of them or the source no longer has them, and the datasets no declared foreign
key joins. The person then makes the choices of a data dictionary import, which
is what this is: a selection is a dictionary that names tables and says nothing
about them ([Start from a data dictionary](#start-from-a-data-dictionary)).

- **Publish now** publishes one change set as a new catalog version. Every
  dataset and field is named from the source, has no description and is marked
  **Unreviewed** until a person confirms it. It is for developers and reviewers
  unless `CATALOG_QUICK_PUBLISH=false`, it needs the domain to be published
  already, and it runs no check against source data.
- **Review first** adds the datasets as drafts to the change set in use
  (`cs_id`), or to a new one, for a reviewer to accept and publish. Nothing is
  marked. Any editor may choose it, and nothing has to be published to try
  them: with that change set selected, Ask answers from its draft, accepted or
  not, when **Draft** is chosen there instead of **Published**. It is the one
  choice for a domain that is itself still a draft in that change set: the
  check answers with `publish_now.allowed` false and the reason, which the
  dialog shows, and the domain and its datasets are reviewed and published
  together.
- **Fill gaps with AI** (`fill`), with Publish now, has a model write the
  labels, descriptions and row meanings in the background, from names, types
  and keys alone and within the `DESCRIBING_*` budget
  ([Filling gaps with a model](#filling-gaps-with-a-model)). It starts ticked
  when a chat model is configured, because tables picked this way have no text
  at all, and the dialog says what it would take before anything is spent.

`POST /api/technical/datasets` takes `tables` (at most 2,000 names), `domain`,
`publish` (`now` or `review`), `fill`, `cs_id` and the `token` of the check the
person read. When the catalog or the source changed since, so that something
else would be written, nothing is written (HTTP 409) and the dialog checks
again. It answers with the `import` record (kind `tables`, listed by
`GET /api/dictionary/imports?kind=tables`), the `change_set`, the `version`
published and the `datasets` made. Published at once, the page that opens is
the import's result under the Technical catalog
(`#/technical/published/{import}`): what was made, **Run checks**, **Review
definitions** and a model's progress. Left for review, the change set opens.
The catalog holds at most `CATALOG_DICTIONARY_MAX_DATASETS` datasets (500)
afterwards: over that the check says how many it would be and asks for fewer
tables ([D-34](../../docs/scale.md#register-of-known-violations)).

**Accept all** is on the page of any change set where more than one proposal
waits. It says first what it covers, then accepts the pending proposals the page
showed that the person's role may accept
(`POST /api/changesets/{id}/accept` with their IDs as `proposals`). One that
needs another role's confirmation, one drafted since and a conflict stay as they
are. It publishes nothing: a reviewer does that afterwards.

**Create draft dataset**, on the table that is open, stages that one table as
a draft in the change set in use and opens its editor
(`POST /api/technical/publish`).

Either way, publishing a table carries over what the database declares. The table's primary
key becomes the dataset's key fields, so the **Model view** marks them `ID`. Each
foreign key between the new table and a table already published in the domain,
or another table published with it, becomes a relationship in the same change
set, in either publish order. The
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

Choose **Collapse sidebar** beside **Workspace** to make 160 pixels of extra
room on desktop. Hover over an icon or focus it with Tab to see its name.
The **Issues** tooltip includes the open count. The dot at the bottom shows
the model status. Choose **Datasets** for the full list or **Expand sidebar**
at the top to bring back individual dataset shortcuts. The browser remembers
the setting across reloads. On narrow screens, **Menu** always opens the full
navigation drawer.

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
are the field's values, keeps their types, and attaches it in the draft.
**+ Lookup field** adds a field that reads a field of a related dataset: pick where
from (a dataset reached by one to three relationships that each lead to one row, such
as *Licenses* or *Licenses › Producers*), then the field. The new field takes that
field's label, data type and value mapping, is marked *lookup* in the list, and shows
where it reads from with **Change…** in place of an expression. Its values are profiled
through the draft, so they show before the dataset is saved, and a profile or key check
that cannot follow a lookup answers 422 with the reason. With no relationship from the
dataset that leads to one row, the dialog says to add one first. The **Model view**
marks a lookup field with ↗. See
[Lookup fields](../../packages/ihub-semantic/README.md#lookup-fields). **Values**
shows every mapped field with rows per code and the codes the mapping misses.

On a dataset's **Relationships** tab, choose **Ask assistant** beside **Edit**
to discuss a join. The row marked **Selected for assistant** and the panel
header show which relationship your next message will use. Selecting another
row's **Ask assistant** switches the relationship and keeps the conversation
and any unsent text. Send a message or choose **Explain this relationship**
when ready. Closing the panel keeps the selection.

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

Open a tile in **Published knowledge** or a card in **Explore knowledge** to
follow a breadcrumb trail through the catalog. For example, from a dataset
choose **Datasets** to return to the list or **Knowledge Studio** to return
to the same session filter and page. The trail survives a refresh. Choosing
a destination in the sidebar or global search starts a new path.

In **Change sets**, paste a full ID into **Find by proposal ID** and press
Enter to open its **Business view**, including proposals in published or
abandoned change sets. The selected proposal is highlighted. **Copy** beside
an ID copies the ID, and the ID itself links to that proposal. The same links
appear on the assistant's proposals and those attached to owner questions.
Opening a proposal leaves the active draft unchanged.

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

### Theme

The UI has two themes. The light one is what everyone gets. The header's
sun and moon button switches to the dark one and back, and the choice is one
person's: it is kept in their browser (`localStorage`, `theme`), and the page
applies it before anything is painted, so a reload does not flash light. No
setting of the deployment and no preference of the operating system chooses
a theme for anyone.

A theme is a set of values for the colour tokens in
`ui/src/styles/tokens.css` and nothing else: the dark theme
(`[data-theme="dark"]`) gives every colour of the light one another value,
and sizes, weights and motion are shared. A style names a role, never a
colour, which the style check enforces, so a new component follows both
themes without knowing of either. The model diagram and the code editor take
their colours from the same tokens. The roles below are described by their
light values.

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
the persona shows an avatar of initials. A dropdown there is drawn, with the
browser's own select unseen over all of it (`Switcher` in
`ui/src/shell/Header.tsx`), so a click anywhere on it opens the list. The
sidebar marks the open page with a soft fill, and the Technical catalog marks
its open table with the same fill over the whole row. Whatever answers a click
shows the pointing hand: links, buttons, dropdowns, boxes to tick and their
labels. Pages build from `StatTile`, `LinkCard`, `Avatar` and
`Tabs segmented` in `ui/index.tsx`. Keyboard focus shows a 3px `--focus` ring.
The conversation message box and the header's dropdowns are the exceptions:
they are focused whenever someone types or has made a choice, so they show a
2px `--brand` edge around the whole control instead. Conversations add
`--radius-xl` for the message box and the user's bubble, `--shadow-sm` under
the message box and `--accent-border`, the hairline around the `--accent-soft`
bubble.

Inter is bundled from the `@fontsource-variable/inter` package, so the UI
requests no external fonts. The header shows the product name. A deployment
adds a logo of its own by placing `logo.svg` in `ui/brand/`, with what the
logo stands for in `name.txt` beside it, and building the UI again: the
header then shows the logo, a divider and the product name, and the text of
`name.txt` is the logo's text alternative. Git keeps nothing in that folder
but its `.gitignore`, so a logo is never committed, and an image built from
the checkout carries it.

Three limits hold whatever a token is changed to:

- Controls are 32 pixels tall with a 6 pixel radius, and cards have a radius
  of 10, so dense tables still fit.
- Input borders use `--border-control`, because a lighter grey falls below
  3:1 contrast against the page.
- Status text reaches 4.5:1 on its own tint: success text is a darker green
  than its border, and warning text an amber of its own.

The browser suite runs axe color-contrast checks on every route, in both
themes and at desktop and phone widths. A token added to one theme needs a
value in the other.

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

## Start from a data dictionary

A team with no modeller can start a catalog from a file it already has. A
**data dictionary** is a file that says, in business words, what tables and
columns mean: one row for each domain, table, column, relationship or example
query. **Data dictionary** in the sidebar (`#/dictionary`) reads one, shows
what importing it would do, and publishes the result in one step. What is
published this way is marked **unreviewed** until a person confirms it, and
every page and every answer that uses it says so.

A row such as

| Type | Domain | Table | Column | Label | Description |
| --- | --- | --- | --- | --- | --- |
| column | Producer Licensing | PRODUCER_LICENSES | LIC_JURIS_ID_C | License state | State that issued the license |

becomes the field `lic_juris_id_c` of the dataset `producer_licenses`,
labelled "License state". Without that row, and with every column brought in,
the same column becomes a field labelled "Lic juris id" from its own name,
with no description.

### The file

A CSV file (also `.tsv` and `.txt`; cells may be separated by a comma, a
semicolon, a tab or a bar), an Excel workbook (`.xlsx`, `.xlsm`) or JSON, of
at most 20 MB and `CATALOG_DICTIONARY_MAX_ROWS` rows (200,000). Every row gives its type
(`domain`, `table`, `column`, `query` or `relationship`), its domain, the
name of its object in the database, a label and a description, and a column's
row also names its table. A workbook may hold a sheet for each type or one
sheet with a type column. A sheet with no type column is read as one row for
each column, with its table said again on each, which is how most modelling
tools export. JSON holds the same rows flat, or domains with their tables and
columns nested. Optional columns give synonyms, what one row of a table is,
whether a column is a key, an example question, the SQL of a query example,
and the two sides and the cardinality of a relationship.

Headers are read as people write them: Table Name, Column Name, Business Name,
Definition and Subject Area need no change, and `dictionary.COLUMNS` lists
every header read as each. Where a header the import needs is not recognised,
the page asks which column of the file holds it and sends the answer with the
file (`mapping`). Nobody edits a file to fit a template. The page and
`GET /api/dictionary/template?format=xlsx|csv|json` download a small filled
dictionary in each format.

### From the file to a catalog

1. **Read.** The file is read a row at a time. A row that cannot be used is a
   problem the check lists with its sheet and row; the rest is still read.
2. **Match.** Tables and columns are found by name in the saved source schema.
   Data types, keys and foreign keys come from there, never from the file.
   The source itself is asked only about table names the saved schema lacks,
   in one statement, and no row of data is read.
3. **Build.** A domain for each domain, a dataset for each table and a field
   for each column that comes in. A relationship is made for each foreign key
   the source declares between two tables that come in and for each
   relationship row of the file. Example questions go to their domain or
   dataset. A query example with SQL is kept as evidence, a verified query
   with the status `evidence`: nothing runs it as an approved answer. To
   review one, choose it under **From query library…** on Knowledge Studio's
   **Add queries** page, which fills in its question and its SQL.
4. **Check.** `POST /api/dictionary/check` writes nothing and returns what an
   import would make, change, leave for review or leave out, and why. The
   person makes the two choices below on what it shows.
5. **Import.** `POST /api/dictionary/import` stages one change set. With
   **Publish now** it is published at once as a new catalog version, with each
   definition it made marked unreviewed. With **Review first** its proposals
   wait for a reviewer, as any change does, and nothing is marked. The import
   carries the `token` of the check the person read: when the catalog or the
   source changed since, so that something else would be written, nothing is
   written (HTTP 409) and the page checks again.
6. **Fill gaps.** When chosen, a model then writes the text the file left out,
   in the background ([Filling gaps with a model](#filling-gaps-with-a-model)).

Importing a file again updates what is still unreviewed with what the file
says now, and does nothing when it says the same. A difference to a
definition a person reviewed or certified is not applied: it waits as a
proposal in a change set of its own. Nothing is deleted, and what someone
removed from the catalog stays out unless **Bring back** is ticked
(`restore`).

Publishing at once is for developers and reviewers, and
`CATALOG_QUICK_PUBLISH=false` turns it off for everyone. Any other editor's
import is left for review. An import, with tables ticked in the Technical
catalog as the import that has no file, is the one place where the catalog
publishes what no person accepted, which is why the result carries a mark
([design principle 5](../../docs/semantic_catalog_ui_and_authoring_design.md#1-design-principles-for-serving-two-audiences)).
An import published at once runs none of the checks against source data that
a reviewed publish runs, so a key or a cardinality the file states is taken
as said until someone chooses **Run checks**.

### The two choices

**How much comes in** (`scope`). Each choice is shown with its own numbers
for this file and what they mean.

- **Only what the dictionary describes** (`dictionary`, preselected): the
  tables and columns of the file, with the key columns the source declares
  for those tables, because joins need them. The rest of the source stays in
  the Technical catalog and can be added later.
- **Everything this connection can see** (`everything`): every table and
  column the app's sign-in to the source can read. What the file does not
  name is labelled from the source's own names and has no description, an
  answer that uses such a definition is likelier to be wrong, and everyone
  who can ask in the app can then ask about all of it through the app's own
  connection. Tables the file does not describe go to the domain named in
  `rest_domain` ("Other tables").

A catalog is built for `CATALOG_DICTIONARY_MAX_DATASETS` datasets (500). A
file that would pass it asks which of its domains to import (`domains`), and
"everything" above it is shown with its numbers and cannot be chosen
([D-31](../../docs/scale.md#register-of-known-violations)).

**Fill gaps with AI** (`fill`). Off unless a chat model is configured, and
offered with an import that is published at once. The choice shows how many
definitions lack text, the model calls, tokens and cost (when the model has a
price) it would take, and that the model is sent names, types, keys and the
file's own text, never rows of data.

### What unreviewed means

A definition is in one of the states **Unreviewed**, **Uncertified** and
**Certified**, with **Stale** and **Failing** as before. Uncertified means a
person accepted the definition and nobody certified it. Unreviewed is the
step below: it was published and no person has read it. The catalog keeps one
row for each such definition (the table `unreviewed`): where it came from
(`origin`), the attributes a model wrote (`written`), the import and when.

| Origin | Shown as | What it means |
| --- | --- | --- |
| `dictionary` | from your dictionary | The file gave its label or description |
| `source` | named from the source | The file does not name it: its label is made from the table or column name |
| `ai` | AI-written | A model wrote some of its text after the import |

The mark is shown in three places, in the same words, always as an icon with
text and never by colour alone:

- **A badge** beside a definition, on its page, in lists and in the side
  panel, with where it came from and **Mark reviewed**.
- **A banner** on Home (the **Definitions to review** tile), on a domain, on
  **Datasets** and on a dataset: how many definitions are unreviewed and by
  which origin, how many are reviewed so far, and a filter that lists only
  the unreviewed ones.
- **A notice above an answer** in Ask that used an unreviewed
  definition: how many, from where, and each one by name with a link.

A mark goes when a person marks the definition reviewed (one definition, the
fields they select, or a dataset with all its fields), certifies one of its
aspects, or publishes an accepted edit of it. A reviewed definition reads as
uncertified from then on: certifying is the step after. `GET /api/review`
returns the totals the tile and the banners show, for the catalog and for
each domain, from one grouped statement. `POST /api/review` with
`{"refs": ["dataset:producer_licenses/fields/lic_juris_id_c"], "nested":
false}` clears up to 500 marks, and `nested` takes a dataset with its fields.

`POST /api/ask` returns a `trust` block with an answer that used published
definitions: the weakest `state` among them, `counts` (`used`,
`unreviewed`, `stale`, `uncertified`, `certified`), `origins` of the
unreviewed ones, and `definitions`, the first 30 that are not certified with
their reference, label, state and origin, weakest first (`more` counts the
rest). The answer's run record keeps the state and the counts, no names
(`ihub_semantic.trust`).

### Filling gaps with a model

A model writes the labels, descriptions, row meanings and synonyms that
definitions lack (`ihub_semantic.gapfill`). It starts after an import when
chosen there, later from the import's page, or from **Describe with AI** on a
domain or a dataset. Before it starts, the page shows what it would take
(`GET /api/dictionary/imports/{id}/fill`, `POST
/api/dictionary/describe/estimate`), worked out without asking the model
anything.

- A dataset is one model call, or one for each part of a wide one (at most 60
  fields and what the model has room to answer). The model may answer that it
  does not know, and that text stays empty: the job does not ask for it
  again, and **Describe with AI** on the dataset asks once more.
- It writes only what nobody wrote: a description, a row meaning or a list of
  other names that is empty, and a label that was made from the source's
  name. Text from the file or from a person is never changed.
- Its text is published every 50 datasets, each definition marked
  **AI-written** until a person reviews it, when the person who started it
  may publish at once. Otherwise, and for a definition a person reviewed, the
  text waits as proposals in a change set of the job.
- It runs beside requests, four datasets at a time, and the page follows it
  from the import's record. **Stop**, the budget and a restart lose nothing:
  **Continue** goes on after the last dataset the model answered, so a job
  asks about each dataset once and its count of datasets described carries
  on. A dataset that all a go may spend wrote nothing for is counted as
  failed and passed, so a small budget cannot hold a job in one place.
- The model is told to write a label the way the labels it was given are
  written, so its labels read as the file's do. A label it writes exactly as
  the import made it from the source's name ("Modified by" for
  `MODIFIED_BY`) changes nothing, so the mark records that a model wrote it
  and no later job asks for it again.
- The page counts the labels, descriptions and row meanings the model left
  empty. A definition with no other names is complete, so those are not
  counted.
- One go spends at most `DESCRIBING_MAX_MODEL_CALLS` calls and
  `DESCRIBING_MAX_RUN_COST_USD`. Each dataset described is a recorded run
  ([Agent runs](#agent-runs)) and its usage goes through the accountant. The
  estimate does not count reasoning tokens, so a reasoning model can cost
  more than the page says: 8% more in the run recorded under D-33 in
  [Designing for production scale](../../docs/scale.md).

### API and terminal

Every route is for editors. `check` and `import` take the file as
`multipart/form-data` with the choices as JSON in the `options` part
(`scope`, `domains`, `rest_domain`, `publish`: `now` or `review`,
`restore`, `fill`, `mapping`, `default_domain`, and with an import the
check's `token`). The server keeps no file between the two.

| Route | What it does |
| --- | --- |
| `GET /api/dictionary` | What the page shows before a file is chosen: the formats and limits, who may publish at once, whether a model can fill gaps and its budget, the size of the catalog and the source, the last imports |
| `GET /api/dictionary/template` | A filled template, `format=xlsx`, `csv` or `json` |
| `POST /api/dictionary/check` | What importing the file would do, with nothing written |
| `POST /api/dictionary/import` | Import it as chosen: one change set, published at once or left for review |
| `GET /api/dictionary/imports`, `GET /api/dictionary/imports/{id}` | The newest imports, 20 by default (`kind=dictionary`, `tables` or `describe` for one kind), and one import with what it made and how far a model's work on it is |
| `GET /api/dictionary/imports/{id}/fill`, `POST` the same | What filling this import's gaps would take, and start it (202) |
| `POST /api/dictionary/imports/{id}/stop`, `.../continue` | Stop a model's work after the datasets it is on, and go on with what is left (202) |
| `POST /api/technical/datasets/check`, `POST /api/technical/datasets` | The same check and import for tables ticked in the Technical catalog, as JSON with no file: what publishing them as datasets would do, and do it. Its record has the kind `tables` |
| `POST /api/dictionary/describe/estimate`, `POST /api/dictionary/describe` | The same for the domains and datasets named, at most 400 names: what it would take, and start it (202) |
| `GET /api/review`, `POST /api/review` | How much nobody has reviewed, which every role may read, and mark definitions reviewed |

A file that cannot be read or is over 20 MB, and an import that cannot go
ahead as chosen, are HTTP 400 with the reason. A file with more rows than
`CATALOG_DICTIONARY_MAX_ROWS` is HTTP 413: reading stops at the limit, and the
message says to import it in parts.

```bash
uv run catalog dictionary template --format csv          # data-dictionary-template.csv
uv run catalog dictionary check my-dictionary.xlsx       # what it would do; writes nothing
uv run catalog dictionary check my-dictionary.xlsx --scope everything --json
uv run catalog dictionary import my-dictionary.xlsx      # publish at once, marked unreviewed
uv run catalog dictionary import my-dictionary.xlsx --review --user a.patel --role business_owner
uv run catalog dictionary imports                        # what was imported, and a model's progress
```

`import --fill` then has the configured chat model write the missing text,
which spends model tokens within `DESCRIBING_MAX_MODEL_CALLS`. The commands
work on the catalog and the source that the workspace's `.env` selects, as
`catalog serve` does.

| Setting | Default | What it bounds |
| --- | ---: | --- |
| `CATALOG_DICTIONARY_MAX_ROWS` | 200,000 | Rows one file may hold, 100 to 1,000,000. A longer file is refused at the limit, without being read to its end |
| `CATALOG_DICTIONARY_MAX_DATASETS` | 500 | Datasets the catalog may hold after an import, or after tables are published together from the Technical catalog, 1 to 2,000. The app is built for 500 |
| `CATALOG_QUICK_PUBLISH` | true | Whether an import, or tables ticked in the Technical catalog, may be published at once. `false` leaves both for review |
| `DESCRIBING_MAX_MODEL_CALLS` | 1,000 | Model calls one go of a fill-in may make, 1 to 100,000 |
| `DESCRIBING_MAX_RUN_COST_USD` | unset | What one go may cost. It needs prices for the chat model ([Model selection and startup](#model-selection-and-startup)) |

### Try it on the licensing sample

```bash
uv run python samples/producer_licensing/dictionary_demo.py
```

This starts the app on a temporary SQLite copy of the seven producer tables
with an empty catalog and no model, and prints the page to open and the file
to choose there:
[`samples/producer_licensing/data_dictionary.csv`](../../samples/producer_licensing/data_dictionary.csv),
64 rows that describe the seven tables, 51 of their 92 columns, three joins
the database does not declare and two query examples. The check finds all of
it in the source, and "only what the dictionary describes" makes 1 domain, 7
datasets, 51 fields and 6 relationships, 67 definitions marked unreviewed;
"everything" brings the other 41 columns in under their own names. Then ask
"Show licenses" in Ask: the answer lists licenses under a notice
naming the six definitions it used. Add `--directory` to keep the catalog
between runs, and set `IHUB_CHAT_MODEL` with its key before starting to try
the fill-in, which then calls that model.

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
| `CATALOG_MEASURE_MAX_AGE_S` | 600 | How long what the source answered to a join's measurement is taken again when a query is read, 0 (never) to a day. Measuring on request always asks the source |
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
Several instances may start together on a server store that holds no catalog
yet: one creates it and publishes the first catalog, and the others wait for
it, up to two minutes, instead of each doing so.

| Setting | Meaning |
| --- | --- |
| `CATALOG_STORE` | `sqlite` (the default), `postgresql` or `azure-sql` |
| `CATALOG_STORE_DSN` | PostgreSQL: a URI, `postgresql://user:password@host:5432/database`. Azure SQL: an ODBC connection string |
| `CATALOG_STORE_SCHEMA` | The schema that holds the tables, `ihub` unless set. It is created when missing |
| `CATALOG_STORE_AZURE_AUTH` | `dsn` (the default: the connection string signs in), or `cli`, `browser`, `service-principal` or `managed-identity`, as for the source and as the same identity |
| `CATALOG_STORE_AZURE_SERVER`, `CATALOG_STORE_AZURE_DATABASE` | The server and database, with every sign-in but `dsn` |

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

Drag the left edge of **Assistant** or **Inspector** to resize the side panel.
With the divider focused, the left and right arrow keys move it, and Home and
End choose the narrowest and widest sizes. Double-click the divider or press
Enter to restore 380 pixels. The browser remembers the width for both tabs.
On a phone the panel fits the screen and keeps the desktop preference for later.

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
reasoning summaries. A step's text, an error, a note or a summary too long for
a few lines shows its start with **Show more**, which opens the whole text and
folds it again. The finished turn keeps a collapsed "Thought for 12s"
summary above its reply. **Stop** ends the turn before its next model or tool
call; proposals and owner questions already created stay for review. Ask
shows the answer's stages the same way and keeps the summary above each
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
dataset or one related to it. Ask sends it with every question. The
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
| `IHUB_CHAT_MODEL` | Selects a generation entry point and model. `openai:model` uses Responses, `anthropic:model` uses Messages and `copilot:model` runs on the GitHub Copilot sign-in of this machine ([guide](../../packages/ihub-copilot/README.md)). |
| `IHUB_EMBEDDING_MODEL` | Selects a separate embedder, e.g. `openai:deployment`, `fastembed:model` for one that runs inside the app ([guide](../../packages/ihub-fastembed/README.md)), or the provider of [a plug-in of your own](../../docs/workspace.md#plug-ins-of-your-own). It is the deployment's: nobody chooses it for themselves. |
| `CATALOG_COPILOT` | Blank: a person may run their own requests on their GitHub Copilot ([A person's own model](#a-persons-own-model)). `off` (`false`, `0`, `no`): nobody is offered it, and a choice made before is not followed. `connect`: an app on one machine uses [Connect](#connect-github-copilot-on-a-shared-server) instead of that machine's sign-in, to try the flow. |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | API root, including the version path, and credential for OpenAI Responses or embeddings. The root defaults to `https://api.openai.com/v1`. |
| `OPENAI_REASONING_SUMMARY` | Optional `auto`, `concise` or `detailed`. Asks the model for reasoning summaries, shown while the assistant and the planner work. Leave unset for models without reasoning summaries; they reject the parameter. |
| `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY` | Messages API root and credential. |
| `IHUB_TELEMETRY` | `noop` by default. `logging` emits one JSON line per model call on the Uvicorn error logger. |
| `IHUB_CAPTURE_CONTENT` | Blank or `true`: [agent runs](#agent-runs) keep their prompts, tool results and replies. `false` (`0`, `no`, `off`): runs keep steps, timings, tokens and tool names only. Logged telemetry includes request and response content only when this is explicitly `true`. Any other value stops startup. |
| `IHUB_RUN_RETENTION_DAYS` | Days a run keeps its content. Blank or `NEVER` keeps it for good. Any other value that is not a positive whole number stops startup. |
| `IHUB_RUN_RESULT_ROWS` | Rows of an answer its run keeps. Blank keeps every row the answer returned, a whole number keeps at most that many, `0` keeps none. Any other value stops startup. |
| `IHUB_MAX_CONCURRENCY`, `IHUB_HTTP_TIMEOUT` | Shared in-process call limit (8) and HTTP timeout in seconds (90). The request retry budget also bounds attempts. |
| `IHUB_HTTP_PROXY`, `IHUB_CA_BUNDLE` | Optional URL of a proxy for requests to models and to GitHub (without it `HTTPS_PROXY` and `NO_PROXY` apply), and path to a PEM file of the certificate authorities to trust. The file takes the place of the public ones, so it holds those as well where the app also talks to a public server. |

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

### A person's own model

A deployment has one chat model, or none. Someone who has a GitHub Copilot
subscription and no access to that model can run their own requests on their
Copilot instead. The choice is one person's: it changes what their questions,
their assistant turns and the fill-ins they start run on, and nobody else's.
The embedding model, the search index and every budget stay the deployment's.

The sidebar's footer names the model the person's requests run on and opens
**Your model**. The dialog offers the deployment's model and **My GitHub
Copilot** with the models that subscription lists, each with GitHub's price
for a million tokens. No model is chosen for anyone: a person picks one the
first time. The dialog also says where their text goes. With Copilot chosen,
prompts go to GitHub Copilot and are billed to their subscription. The
embedding model is named and cannot be changed there: with
`openai:text-embedding-3-small` it reads "your question is also sent to OpenAI
to be embedded, on this deployment's account", the provider being named as
its plug-in says it is called, and with a `fastembed:` model that the
question is sent nowhere.

Example: `j.doe` chooses GPT-6 Luna of their Copilot on a deployment with no
chat model and `fastembed:bge-small-en-v1.5`. Their question "where does each
agent live" is planned by `copilot:gpt-6-luna` after a search by words and
meaning, and `/api/usage?group_by=author` shows the call under their name with
its cost. `m.chen` on the same server chose nothing: the same question is
answered by the rules, as before.

Whose Copilot it is depends on how the app knows its people. With
`CATALOG_IDENTITY_MODE=demo` the app runs on one person's machine, and every
persona uses that machine's Copilot sign-in (`copilot login`). A server that
takes identities from a gateway (`trusted_proxy`) never uses a sign-in of its
own: each person connects their own GitHub account, as the next section
describes, and until the deployment is set up for that nobody is offered
Copilot there.

Copilot also needs its runtime, a program the Copilot SDK starts on the
server. Where the server keeps none and is told to download none
(`COPILOT_SKIP_CLI_DOWNLOAD=1`), nobody is offered Copilot, however they sign
in. The container image is told so always, and keeps none when it was built
with `COPILOT_RUNTIME_SOURCE=none`. **Your model** shows the choice greyed out with the reason, "This
deployment holds no GitHub Copilot runtime and downloads none
(COPILOT_SKIP_CLI_DOWNLOAD), so nobody here can use their own Copilot.", the
Copilot requests below answer 409 with the same sentence, and someone who
chose a Copilot model where it was offered runs on the deployment's model.
The app reads this from the files the server keeps, once a minute at most,
and starts no runtime to find out.

| Request | What it does |
| --- | --- |
| `GET /api/me/chat` | The caller's choice, the deployment's chat model, whether Copilot is offered (and why not), and the embedding model. Also in `/api/status` as `chat`; `llm` there is the model the caller's requests run on. Asks Copilot nothing. |
| `GET /api/me/chat/copilot` | Whether the caller's Copilot is signed in, as whom, and its models with limits and prices. The first call on a machine starts the Copilot runtime. |
| `PUT /api/me/chat` | `{"provider": "copilot", "model": "<id>"}` or `{"provider": "deployment"}`. Refused for a model the subscription does not list or that cannot call tools, and, on a deployment with a run cost cap, for one GitHub lists no price for. Open to every role, a viewer included. |
| `POST /api/me/copilot/connect` | On a shared server: the address at GitHub to send the caller to. |
| `GET /api/me/copilot/callback` | Where GitHub returns them. Keeps their token and redirects to the app with `?copilot=connected`, or with one word for what went wrong. |
| `DELETE /api/me/copilot` | Forgets the caller's token, ends it at GitHub, and puts their requests back on the deployment's model. |

The choice is a row in the catalog's store (`chat_choices`,
`ihub_semantic.chat_choice`). A request reads it at most once in 15 seconds
for a person, so a choice made on one instance of the app is followed by the
others within that time, and on the instance that wrote it at once. Work that
outlives its request (a streamed answer, a fill-in) keeps the model the
request had. A reset of the catalog forgets every choice.

### Connect GitHub Copilot on a shared server

A server that many people use has no Copilot sign-in of its own, and must not
have one: every call would be billed to one account. Each person connects
their own GitHub account instead. The deployment registers a GitHub App, which
is an application people authorize at GitHub, and the app keeps the token
GitHub gives it for each person who does.

Example: `m.chen` opens **Your model**, picks **My GitHub Copilot** and
presses **Connect GitHub Copilot**. Their browser goes to GitHub, they approve,
and GitHub returns them to the dialog, which now lists the models of their
subscription. They pick one. Their next question is planned on their own
Copilot, and `r.kim`, who connected nothing, is not affected.

Register the App under the organization whose members will connect
(Settings, Developer settings, GitHub Apps):

| Field | Value |
| --- | --- |
| Callback URL | The app's address followed by `/api/me/copilot/callback` |
| Expire user authorization tokens | On, so the app holds a token of eight hours and renews it |
| Request user authorization (OAuth) during installation | Off |
| Webhook | Not active |
| Permissions | GitHub's guide for this flow names none. See "Not checked" below. |

| Setting | What it is |
| --- | --- |
| `COPILOT_APP_CLIENT_ID`, `COPILOT_APP_CLIENT_SECRET` | The App's client ID and a client secret made for it. |
| `COPILOT_APP_CALLBACK` | The callback URL exactly as registered. The app returns people to the address before `/api/me/copilot/callback`. |
| `COPILOT_TOKEN_KEY` | The key people's tokens are encrypted under. Make one with `uv run catalog copilot-key`. Several separated by commas: the first encrypts and every one decrypts, which is how a key is replaced. |
| `COPILOT_APP_HOST`, `COPILOT_APP_API` | Only for GitHub on its own address. Blank is `https://github.com` and `https://api.github.com`. |

Connect is off until all four of the first settings are set and valid, and
the dialog says which one is missing. All instances of a deployment need the
same values.

What the app does with what it is given:

- **Only the person who started is connected.** The address the app sends
  someone to carries who started, encrypted under the deployment's key, and
  GitHub returns it. A return is accepted within ten minutes, from that person
  alone as the gateway names them, and GitHub takes each code once. A link made
  for `m.chen` and opened by `r.kim` connects nobody. The code can be exchanged
  only by this server (PKCE, and the client secret).
- **Tokens are encrypted in the store.** A row of `connections` holds the
  token and its refresh token encrypted, and the GitHub login in the clear to
  show which account was connected. Neither token is written to a log, a run
  record or telemetry. The server's access log does show the callback address
  with its code, which GitHub has by then spent.
- **A token is renewed before it runs out.** GitHub's token lasts eight hours
  and the Copilot runtime wants more than one hour of it, so a token with less
  than 90 minutes left is renewed at the person's next call. Renewing spends
  the refresh token, so one caller renews under a lease on the row and every
  other instance waits for what it wrote, up to 20 seconds.
- **A connection that ended says so.** When GitHub refuses a renewal (the
  person revoked the App, or six months passed without a call), the row is
  deleted and their next request asks them to connect again.
- **Disconnect** deletes the row, asks GitHub to end the token, and puts the
  person's requests back on the deployment's model.

Without the key a stored token cannot be read: after changing
`COPILOT_TOKEN_KEY` without keeping the old one beside it, everyone connects
again. A reset of the catalog deletes every connection.

`CATALOG_COPILOT=connect` makes an app on one machine use Connect too. Its
personas are not authenticated, so there the returned state alone says who
started.

Not checked, because it needs a deployment's own GitHub: which permission
GitHub wants the App to have for Copilot requests, whether an organization's
policy lets its members authorize the App, and GitHub on its own address.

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
[A priced example for OpenAI, Anthropic and a provider of your own](../../docs/workspace.md#token-accounting-and-run-limits)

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

Every turn of the modeling assistant, every answer from `POST /api/ask`, every
[investigation](#run-an-investigation) and
every query Knowledge Studio interprets with the model is recorded as a run,
and so is each Studio validation, without an external observability service. The catalog
writes runs to its own SQLite file and serves them to developers and
reviewers. `ihub_semantic.runlog` records a run and
[the semantic guide](../../packages/ihub-semantic/README.md#recorded-runs)
describes what a record holds.

A run keeps:

- who asked, in which domain and change set, the conversation or Studio
  session it belongs to, the agent (`assistant`, `answering`, `studio`,
  `describing` for a fill-in or `investigation`), and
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
  schemas, output limit, the reply, tool calls requested, reasoning summaries
  (not for an investigation),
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
answers to questions that viewers asked. Anyone can read an answer of their
own again: that one part of a run is served to the person who asked, as a turn
of their [conversation](#conversations). A tool result the model saw is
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

Ask and the modeling assistant keep each conversation on the server,
so a follow-up is read with what came before it. A request names its
conversation with `session` and its question-and-answer unit with `turn`, both
chosen by the page. The server stores the turn and reads the question with the
turns asked before it. Asking with the same `turn` again (Retry, or a
refinement or **Ask again** on Ask) replaces that turn and reads only the turns
before it. A request without `turn` works as before: `/api/ask` answers the question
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
A stored turn names the run whose answer it holds (`run_id`), so a
conversation's turns lead to their full traces. A turn asked again and stopped
keeps its earlier answer and that answer's run. A follow-up is not shown the
earlier turns' tool calls.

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
planner reads each question on its own and says so in its notes, and Ask
continues only turns asked of the same domain.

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
written costs the follow-up its context, never the answer. The assistant
panel starts a new conversation when the page is reloaded, and its stored one
is not shown again. Ask shows a person their conversations again, as described
below.
`ihub_semantic.conversation_store.ConversationStore` is the contract another
database implements, supplied as `ai.Services.conversations`.

A person reads their own conversations with the answering agent again,
whatever their role, and nobody else's (`catalog_api.conversations`):

- `GET /api/conversations` lists them a page at a time, the one added to last
  first. Each is called by the start of its first question. `domain` keeps
  those with a question asked of that domain, and `q` those with a question
  that holds the text, in any case. Page with `limit` (30, at most 50) and the
  `next` cursor.
- `GET /api/conversations/{id}` returns one with its latest turns, oldest
  first. A turn has its question, when it was asked, its status and outcome,
  its row count, its plan in one line and what was said instead of an answer.
  It has no rows. `limit` (20, at most 50) and `before` (a turn's `seq`) read
  further back, and a page of long questions ends early instead of carrying
  more than 100,000 characters.
- `GET /api/conversations/{id}/turns/{turn}` returns the answer the person was
  shown for that turn, read from the turn's run. `state` is `recorded` when
  there is one: `answer` has the shape `/api/ask` returned, with the rows the
  run kept (`rows_kept` of `row_count`), `asked` has the settings of that
  attempt for asking it again, and `answered_at` says when. Its `trust` is
  worked out from the published catalog as it stands now, not as it stood
  then. Otherwise `state` says why there is no answer to show: `pending` (the
  turn was stopped or failed), `running`, `off` (the deployment keeps no run
  content), `pruned` (the content is past `IHUB_RUN_RETENTION_DAYS`) or
  `missing`. Only the answer leaves the run this way. Its prompts, steps and
  model calls stay with developers and reviewers.
- `DELETE /api/conversations/{id}` deletes one with its turns. The runs of
  its turns are the deployment's record of what was asked, and stay until
  their own retention ends.

Someone else's conversation answers 404, as one that does not exist would.
With `ANSWERING_HISTORY_TURNS=0` nothing is kept, so the list is empty.

**Ask** is the page over these. Beside the conversation it lists the person's
conversations in the domain chosen in the header, the one added to last first,
under **Today**, **Yesterday**, **Previous 7 days** and **Older**. Each is
called by its first question. The search keeps those with the text in any of
their questions, and a conversation's menu deletes it after asking. The
address names the conversation (`#/ask/<id>`) from its first question on, so
a reload, **Back** or a bookmark opens it again. `#/verify`, the page's
address before it was called Ask, opens Ask.

A conversation opened again shows its latest 20 turns, and **Show earlier
questions** reads the ones before them, 20 at a time. The answers of the
latest three turns are read from their runs by themselves. An earlier turn
shows its question, its outcome ("It returned 1,204 rows.") and its plan in
words ("Planned as rows of licenses; counted by state.") until **Show the
answer** reads it, so opening a long conversation costs three run reads and
not one for every turn. An answer read back says when it was given and that it
is shown as it was then, with the rows its run kept and the trust notice the
published catalog gives it now. **Ask again** runs the question afresh as the
same turn, on the published model or on the change set it was asked in while
that is still the active one. A turn whose run holds no content
(`IHUB_CAPTURE_CONTENT=false`, or older than `IHUB_RUN_RETENTION_DAYS`) says
so and keeps its question, outcome and plan. A question that was declined
says why, and one that was offered approved questions or asked for inputs
says that. A follow-up needs none of this to be on the page: the server reads
it with the turns it kept.

Opening another conversation or starting a new chat stops a question that is
still running. Its turn stays in its conversation, to ask again. Another
persona starts a new chat. Choosing another domain in the header opens Home,
as it does from every page, and Ask then lists that domain's conversations. A
conversation opened by its address switches the header to the domain it was
last asked in. With `ANSWERING_HISTORY_TURNS=0` the page has no list and its
address names no conversation: it is one conversation that a reload ends.

### Reading runs

Developers and reviewers read everyone's runs. Business owners and viewers
get 403.

- `GET /api/runs` lists runs newest first. Filter with `agent`
  (`assistant`, `answering`, `studio`, `describing`, `investigation`), `status` (any status, or `failed` for error,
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
- `GET /api/runs/{id}/context/proposals/{pid}` returns `state: available`
  and `excerpt` for a complete proposal section in the first recorded
  assistant request. Other states are `omitted`, `off`, `pruned`, `no_request`
  and `unavailable`. A missing run or section, or a mismatch with the optional
  `cs` query parameter, returns 404. The lookup works even if the original
  change set is no longer available.
- `GET /api/status` reports `observability.capture_content`,
  `observability.retention_days` and `observability.result_rows`.

**Agent runs** in the sidebar lists runs with totals and filters kept in the
address. Developers and reviewers can also choose **Inspect run** on an
assistant reply or an answer in **Ask**. When an answer has a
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

In a modeling assistant run, open **Gathering context** on the **Timeline**
or go to **Prompt**. In **Context sections**, click a proposal ID to open
its current review in **Change sets**. **Original prompt excerpt** shows
the exact section from the first model call, including the status at that
time. It explains when the proposal was left out, the run made no model
request or the full section was not retained. Only developers and reviewers
can read excerpts. Use **Back to run timeline** or browser Back to return to
the same step and proposal. From **Prompt**, returning also restores the
selected model call. IDs under **What came of it** link to proposals the
run created and return to **Overview**.

**Overview** shows the input, environment, output and any retained result
rows. **Prompt** shows the system prompt, context, conversation and tools for
the selected model call. **Usage** groups input estimates, reported tokens,
execution totals and transport figures by call. **Raw** shows the stored
record with references to its content.

In a Knowledge Studio session, **Agent runs** in the header
lists the session's runs and a query's **Semantic observations** link to the
run that produced them. The pages are in `ui/src/pages/Runs.tsx` and
`ui/src/pages/runs`.

## Agents and skills from Git

Teams keep agents, skills and instructions for GitHub Copilot in their
repositories. The app reads those same files, so a team writes them once, in
Git, and reviews them there. [Investigations](../../docs/investigations.md)
says what they are for and what was decided about them. This part covers which
repositories are read, and how.

### Which repositories

`IHUB_REPOSITORIES_FILE` names a JSON file with one entry for each repository,
under its address. Without the setting the feature is off and nothing of it
shows. Keep the file out of Git: a checkout ignores `repositories.json` at its
root.

```json
{
  "https://github.example.com/data/agent-files": {
    "branch": "main",
    "tools": {
      "catalog/get_metric": "definition",
      "catalog/get_lineage": "lineage"
    }
  },
  "https://github.example.com/data/drafts": {"branch": "main", "access": "developers"}
}
```

| Field | Meaning |
| --- | --- |
| `branch` | The one branch whose files are used. Required. A shared deployment names the branch that changes reach through review. On your own machine it can be the branch you are working on, to try a skill before it is merged |
| `tools` | Which read of the catalog a tool name in this repository stands for: `definition` reads one published definition, `lineage` what a definition rests on and what uses it. An agent that asks for a tool that is not here is not given it. A name is one tool of a server, like `catalog/get_metric`: a pattern, or a tool of Copilot itself such as `read`, is refused |
| `access` | `everyone` who uses the app, which is the default, or `developers` for developers and reviewers alone |

Listing a repository is the decision to let people use what it holds, so
whoever can change this file or the branch it names is trusted with that. The
file is read again whenever it changes. A repository, branch or tool taken out
of it is out of use with the next request. A file with a mistake lists nothing,
and the page and `GET /api/repositories` say which entry is wrong.

### Signing in to GitHub

The app sends requests to GitHub's REST API itself. It only reads, and only what
its sign-in may read.

- **On your own machine**, install GitHub's command-line tool and run
  `gh auth login --hostname github.example.com` once. It opens the browser, and
  you sign in as you always do, single sign-on included. At each sync the app
  asks `gh` for that sign-in (`gh auth token`) and keeps no copy. It uses `gh`
  for nothing else.
- **In a container on your own machine** there is no `gh`. Make a token that can
  only read the listed repositories: on GitHub under **Settings**, **Developer
  settings**, **Personal access tokens**, **Fine-grained tokens**, with **Only
  select repositories** and the permission **Contents** as read-only. An owner
  of the organization may have to approve it. Put it in `.env.container` as
  `CATALOG_GITHUB_TOKEN`, and the file that lists the repositories in `certs/`,
  which the container sees as `/certs`. A copy of what `gh auth token` prints is
  no substitute: on github.com, and on GitHub Enterprise Server from version
  3.23, the sign-in that `gh` makes expires, and a copy of it stops working when
  `gh` renews it.
- **On a server that people share** (`CATALOG_IDENTITY_MODE=trusted_proxy`) the
  app uses `CATALOG_GITHUB_TOKEN` alone and never the sign-in of the account it
  runs as. Give it such a token too.

`CATALOG_GITHUB_TOKEN` comes before `gh` wherever it is set. It is a sign-in to
one server, so with it the file can list repositories of one server only. The
address says where GitHub's API is: `https://HOST/api/v3` for GitHub Enterprise
Server, `https://api.github.com` for github.com and `https://api.NAME.ghe.com`
for GitHub Enterprise Cloud on an address of its own.

Two settings of the network matter here:

- `IHUB_HTTP_PROXY` sends requests to models and to GitHub through one proxy.
  Where GitHub is inside your network and only the model is beyond the proxy,
  leave it out and set `HTTPS_PROXY` and `NO_PROXY=github.example.com`.
- Where the server's certificate comes from an authority of your own network,
  `IHUB_CA_BUNDLE` names the file with that authority's certificate. In a
  container that file goes in `certs/` too.

### A sync

A sync is started by a developer or a reviewer. It asks which commit the branch
is at and reads the files of that commit that Copilot would use: agents, skills,
instructions and declared MCP servers. The
[package's guide](../../packages/ihub-assets/README.md) lists the rules. Then it
puts the whole reading in use at once and says what changed.

- A sync that fails changes nothing. The files read before stay in use, and the
  repository shows when the last sync was tried and why it failed.
- A file that cannot be used is shown with the reason, and is not used. The
  text it had before is not used either.
- Syncing an unchanged branch asks GitHub one question and changes nothing.
- One sync of a repository runs at a time, and one that was overtaken by a
  later one cannot put its older commit in use.
- A sync reads at most 1,000 files of up to 200 KB each and 10 MB in all, within two
  minutes. It runs nothing it reads, follows no link and contacts no server that
  a file names.

### The Agent assets page

**Agent assets** (`#/assets`) is in the navigation of developers and reviewers
where the file is set up. It lists the repositories with **Sync now**, and
below them everything that was read, found by name, path or description and
grouped by kind, repository or status.

| Status | Meaning |
| --- | --- |
| Ready | An investigation can use it |
| Listed only | An MCP server, a prompt file or something made for the editor. It is shown and takes no part in a run |
| Incompatible | It is well formed and not for use here, such as an agent made for the editor, or two agents with one ID |
| Invalid | It cannot be read as what it is, such as an agent without a `description` |

A file opens beside the list with its text, its place in Git at the commit
that was read, and what goes with it: the instructions an agent is always
given, the texts a skill names, the files one brings in. For an agent that is
ready, **Tools** says of each tool it asks for whether a run gives it. An agent
that asks for `catalog/get_metric` and `Bash`, in a repository that binds the
first to `definition`, gets "Read one published definition" and nothing for
`Bash`. A file's text is shown as text: HTML, scripts and images in it are not
rendered.

| Route | For developers and reviewers |
| --- | --- |
| `GET /api/repositories` | The repositories listed and how each stands: the commit in use, how much of each kind and state it holds, what the last sync changed, why one failed |
| `POST /api/repositories/sync` with `{"repository": "github.example.com/data/agent-files"}` | Syncs one. 409 while another sync of it runs, and 502 with the reason when GitHub cannot be read |
| `GET /api/assets` | What the commits in use hold, a page at a time. Takes `repository`, `kind`, `state`, `q` and `by` (`kind`, `repository` or `state`) |
| `GET /api/assets/KEY?repository=ID` | One of them with its text. The key names a file for as long as it keeps its place in Git |

**Preview context** on an agent or a skill opens the form below with it picked.

### Ask with an agent of your team

An investigation answers a question about one published metric or dataset with an
agent and skills of one of these repositories. Everyone who uses the app may
investigate, with the repositories that are open to them.

**Investigate** is beside the name of each published metric and dataset. It opens
a form with the question, the agent, and up to five skills. Where there is one
agent it is picked already. **What the run would use** says at once which files
and definitions the agent gets, what it may read, for how long, and whose chat
model receives all of it:

> **Data Steward** with **explain-metric** gets 3 files of data/agent-files and 3
> definitions. It may read up to 3 more definitions, has 2 minutes, and changes
> nothing.

**Review context** opens the rest: the commit, why each file applies or was left
out, the tools the agent asks for and is not given, and what nobody has explained
yet. The folder worked in and the files the question is about are chosen there.

| Button | What it does |
| --- | --- |
| **Run** | Runs what was shown. When a file, a definition or a setting changed since, nothing runs. The page says what changed and shows the new context |
| **Stop** | Ends the run at its next step. Going to another page does not end it, and a note says when it has ended |
| **Retry**, after an error | Sends the same press again. A run that had started is joined, and not run twice |

The answer has an address of its own. Each statement links to the definitions it
cites. One that cites something the run did not have, or nothing, says **Not
verified** and why. **Still open** lists what nobody has explained, and **Ask the
business owner** sends such a point to that person's questions on **Issues**. Their
answer then shows on the investigation. **What it used** has the definitions, the
files at their commit, the reads and the tokens. A definition that was changed
since the answer is named above it.

**Investigations** in the navigation lists a person's own, found by question or by
definition. Nobody else sees them there. Developers and reviewers see each run
under [Agent runs](#agent-runs), like every other run.

Where nothing can run, the page says why. Without a chat model **Run** is off.
Developers and reviewers are told which setting is missing or what to sync, and
everybody else whom to ask. The pages are in `ui/src/pages/Investigations.tsx` and
`ui/src/pages/investigations`. The routes below are what they use.

### Preview an investigation

Before anything runs, a preview says what a run would use:

```bash
curl -s http://127.0.0.1:8000/api/investigations/preview \
  -H 'X-User: m.chen' -H 'X-Role: viewer' -H 'Content-Type: application/json' \
  -d '{"ref": "metric:active_licenses", "repository": "github.example.com/data/agent-files",
       "agent": ".github/agents/steward.agent.md", "skills": [".github/skills/explain-metric/SKILL.md"]}'
```

| Part of the answer | What it says |
| --- | --- |
| `files`, `excluded` | Each file that applies, with the commit's link and the reason, and what is left out and why. `directory` and `targets` of the request say which folder is worked in and which files the question is about: instructions for `**/*.sql` apply once such a file is named |
| `evidence`, `links` | The definitions a run is given, and those near them it may read |
| `gaps` | What nobody has explained, such as "Code S appears in the data, and “License status” does not explain it." It comes from the catalog and from data checks that ran before |
| `tools` | The reads the agent is given, and what it asks for and is not given |
| `model` | The chat model that receives all this, and whether it is the deployment's or the person's own |
| `blocking` | Why nothing can run as it was asked: an agent made for another client, an instruction file that cannot be read, no chat model, or files too long for the model |
| `fingerprint` | Stands for exactly this. It changes when a file, a definition, a limit or the model does, and not with the question |

`GET /api/investigations/choices?ref=metric:active_licenses` lists the agents and
skills the person can pick, found with `q`. `INVESTIGATION_READS` (3) and
`INVESTIGATION_SECONDS` (120) limit a run.

### Run an investigation

`POST /api/investigations` takes the preview's request with two things more:
the `fingerprint` the preview gave, and a `key` that the caller makes up for
this press of Run.

```bash
curl -s http://127.0.0.1:8000/api/investigations \
  -H 'X-User: m.chen' -H 'X-Role: viewer' -H 'Content-Type: application/json' \
  -d '{"ref": "metric:active_licenses", "repository": "github.example.com/data/agent-files",
       "agent": ".github/agents/steward.agent.md", "skills": [".github/skills/explain-metric/SKILL.md"],
       "question": "What counts as an active license?",
       "fingerprint": "THE FINGERPRINT OF THE PREVIEW", "key": "first-press"}'
```

The chat model is sent what the preview showed. It answers, or asks to read one
more definition. The app makes that read while reads are left, the agent has
the tool, the repository is still open to the person and the definition is
published. Otherwise it tells the model why not. Every read the model asks for
counts, also a refused one. With `Accept: text/event-stream` the steps arrive
as they happen, as they do for `POST /api/ask`.

| Part of the answer | What it says |
| --- | --- |
| `statements` | What the model says, one point each, with the ids it `cites`. A statement is `verified` when every id it cites names something this run was given or has read, and `missing` has those that do not. That says where the statement comes from, and not that it follows from there. `names` has what people call each cited id that is published now |
| `open_points` | What is still open: what the app found (`codes`, `unchecked`, `check`, `key`, `row_meaning`, `unreviewed`), then what the model says is open (`model`) |
| `reads` | Each read the model asked for, and the reason where it was refused |
| `evidence`, `files` | The definitions given and read, each with `now`: `same`, `changed` or `gone` since the run. The files with links to the commit that was used |
| `status`, `reason` | `ok`, or `unanswered` when the model stated nothing, `limit`, `stopped` and `error` with the reason. What the app found open is there however a run ended |

409 says why nothing ran. `kind` is `changed` when something the preview showed
is no longer so, `blocked` for what the preview lists under `blocking`, `running`
while a request with the same `key` is under way, and `used` when that key came
with another request. A key that is sent again after its run ended returns that
run and starts none.

### A person's own investigations

| Route | For the person who asked |
| --- | --- |
| `GET /api/investigations` | Theirs, the latest first, a page at a time. Takes `ref`, `q` (text in the question or the definition's name), `limit` (30, at most 100) and `cursor` |
| `GET /api/investigations/ID` | One of them, with the same parts as the answer above |
| `POST /api/investigations/ID/questions` with `{"point": 0, "note": "…"}` | Sends that open point to who can settle it, as a question on **Issues**. One that is already being asked is not asked twice. The investigation then shows the question and its answer |
| `DELETE /api/investigations/ID` | Deletes it. Its run stays with the deployment's [agent runs](#agent-runs), under the same id, until its own retention ends |

Somebody else's investigation answers 404. When its repository is no longer open
to the person, an investigation says what was asked and when, and withholds the
rest. Investigations are kept with [conversations](#conversations): in
`conversations.db` or the configured store, for `IHUB_CONVERSATION_RETENTION_DAYS`
after they were started.

### Try it in five minutes, without a GitHub server

This starts the licensing sample beside a stand-in for GitHub's API
(`catalog_api.testing.GitHub`): the team's repository is a folder on your
machine, and a file changed there is a new commit. The catalog is made for the
demonstration and goes with it.

```bash
npm --prefix apps/catalog/ui run build   # once
uv run python samples/producer_licensing/investigation_demo.py
```

The answers come from the chat model your settings name (`IHUB_CHAT_MODEL`), or
from your GitHub Copilot, chosen under [Your model](#a-persons-own-model) at the
foot of the sidebar. Without either, everything but **Run** works.

1. As `j.doe`, a developer, open **Agent assets** and press **Sync now**. The
   agent *Data Steward* and two skills are ready to use. The MCP server is
   listed, and nothing contacts it.
2. In the header become `m.chen`, a viewer. Open **Metrics**, then *Active
   licenses*, and press **Investigate**.
3. Ask "What counts as an active license?" and pick the skill *explain-metric*.
   **What the run would use** says how many files and definitions the run gets
   and what it may read. **Review context** has the commit, the reason for each
   file, and what is open already: code S appears in the data, and *License
   status* does not explain it.
4. Press **Run**. Each statement links to the definitions it cites. **Ask the
   business owner** sends the open point, with a note if you add one, to that
   person's questions on **Issues**.
5. Press **Change and run again** and leave the form open. Add a line to the
   skill in the folder the server printed, `.github/skills/explain-metric/SKILL.md`.
   In a second tab, as `j.doe`, sync again. In the first tab **Run** now says
   that the team's files have changed since the preview, and runs nothing. Press
   it again to run with the new file. Under **Investigations**, the first answer
   still names the commit it used.

`--folder` keeps the repository in a folder of your own between starts.
`samples/producer_licensing/studio_demo.py --agent-files FOLDER` lists the
folders `agent-files` and `drafts` of a folder beside an empty catalog, which
is what the browser suite runs on.

Whether the answers of a chat model are good is measured on the same files:

```bash
uv run python -m ihub_semantic.evaluate_investigations --llm --output report.json
```

It asks seven questions and checks what each answer cites, says and does not
say ([what it checks](../../packages/ihub-semantic/README.md#embedding-the-catalog-in-another-application)).

### Try it on a repository on GitHub

The same sample, with the files read from GitHub and nothing in its place:

```bash
uv run python samples/producer_licensing/investigation_demo.py --repositories repositories.json
```

1. [Sign in to GitHub](#signing-in-to-github).
2. Write `repositories.json` at the root of the checkout, with the address and
   the branch of a repository ([the fields](#which-repositories)). For one to try
   with, start the demonstration once with `--folder FOLDER` and push
   `FOLDER/agent-files` to a private repository of your own.
3. Start the demonstration as above, open **Agent assets** as `j.doe` and press
   **Sync now**. Where the sign-in, the address or the branch is wrong, the page
   says so.
4. Go on with step 2 of the five minutes. To see a change arrive, push one to
   that branch and sync again.

What has been tried on GitHub itself, by 31 December 2026: on github.com two
public repositories read whole without a sign-in, the list of a third with
60,913 files, which GitHub gives only in parts, a fourth that had moved, and a
token that GitHub refuses, in a container too; and what the app asks of `gh`,
with version 2.108. Not yet tried: a private repository, single sign-on, and
GitHub Enterprise Server.

## Additional providers and retrieval

A provider that is not in this repository is installed as
[a plug-in of your own](../../docs/workspace.md#plug-ins-of-your-own) and
configured with the settings its own guide names. Plug-ins are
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
conversation the question belongs to, with `turn` naming the question within it. **Ask** shows the
suggestions as "Did you mean…", offers the example questions under a declined
question, marks draft answers "Unapproved draft", states
how each answer was routed, and gives developers and reviewers the planner
choice and the trace panel. The page is a conversation: each question and its
answer stay on screen until **New chat** or a change of persona or domain, and
come back after a reload, because the address names the conversation. A question is read with the conversation's earlier turns,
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
