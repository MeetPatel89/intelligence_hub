# How retrieval works

This guide follows a question from the moment it arrives to the text a chat model reads: which catalog texts
are searched, how they are ranked by words and by vectors, how the two rankings are combined, and what
decides which of the results reach the prompt. Each step names the function and file that does it.

Three notebooks in [`docs/notebooks`](notebooks) run the same code on a catalog you choose, so you can watch
each step for a question of your own (section 8):

1. [What is searched](notebooks/01_what_is_searched.ipynb): cards, the word index and the vector index.
2. [One question, step by step](notebooks/02_one_question_step_by_step.ipynb): terms, the word ranking,
   the vector ranking, fusion and the hits, with the arithmetic redone by hand.
3. [From hits to the prompt](notebooks/03_from_hits_to_the_prompt.ipynb): dataset ranking, the catalog
   context, the messages sent to the model, and the modeling assistant's context.

**There is no reranking model.** A search ranks cards by words (BM25F) and by vectors (cosine), and combines
the two by place (reciprocal rank fusion). That is its last step. What then decides what a model reads is
plain code: the ranking of datasets from the cards credited to them (`routing.rank_datasets`), and the fitting
of the prompt to its token budget (`cards.planner_context`, `assistant_context.build`). Section 6 describes
both, and where a reranking model would go if one were added.

## 1. The path of a question

Two agents use retrieval. Both search the same cards with the same function, `ihub_semantic.retrieval.search`.

```
POST /api/ask  (answering)                         POST /api/assistant  (modeling assistant)
   │                                                  │
   ├─ verified queries   studio.consumption           ├─ sections         assistant_context.build
   │    select_recipe ──────────► search               │    selection, dependencies, named tables, …
   │                              (kinds=verified_query)│    catalog candidates ──► search (anchor=selection)
   ├─ dataset ranking    routing.rank_datasets         │
   │                         └──► search               ├─ tool search_catalog ───► search (limit 20)
   │                              (ROUTING_KINDS)      │
   ├─ catalog context    cards.planner_context         └─ chat model (tool loop)
   └─ chat model         planner.plan_llm
                                        │
                     ihub_semantic.retrieval.search      scope: domain, kinds, draft or published
                                        │
                     ihub_retrieval.search               terms → words (BM25F) ┐
                                                                  vectors (cosine) ├─ fusion → hits
                                                          anchor (likeness) ┘
```

| Step | Function | File |
| --- | --- | --- |
| Cards made for every object, field and source table | `retrieval.documents`, `cards.card`, `cards.field_card`, `cards.table_cards`, `cards.mapping_cards` | `packages/ihub-semantic/src/ihub_semantic/retrieval.py`, `cards.py` |
| Words written to the word index | `indexing.write_words`, `storage.fulltext.current()` | `indexing.py`, `storage/fulltext.py` |
| Vectors written to the vector store | `indexing.Indexer`, `ihub_retrieval.index_documents` | `indexing.py`, `packages/ihub-retrieval/src/ihub_retrieval/__init__.py` |
| Scope chosen | `retrieval.search` (`_view`) | `retrieval.py` |
| Question read into terms, misspellings replaced | `ihub_retrieval.spelled`, `analysis`, `spelling` | `packages/ihub-retrieval/src/ihub_retrieval/` |
| Word ranking | `ihub_retrieval._Words`, `ranking.score_counts` | `__init__.py`, `ranking.py` |
| Vector ranking | `ihub_retrieval._dense`, `_nearest` | `__init__.py` |
| Fusion and hits | `ihub_retrieval.reciprocal_rank_fusion`, `search` | `__init__.py` |
| Verified queries | `studio.consumption.select_recipe` | `studio/consumption.py` |
| Dataset ranking | `routing.rank_datasets` | `routing.py` |
| Catalog context for the planner | `cards.planner_context` | `cards.py` |
| Planner prompt | `planner.plan_llm` | `planner.py` |
| Assistant context | `assistant.build_context`, `assistant_context.build` | `assistant.py`, `assistant_context.py` |

The UI's pickers (`GET /api/model/search`, `catalog_api.modelview.search`) are not retrieval: they keep the
objects whose names contain what was typed, so a person finds what they spell.

## 2. Cards: what one document is

Retrieval never searches rows of data. It searches **cards**: one short text per catalog object, per dataset
field and per discovered source table. `retrieval.documents(model, tables)` makes them, and each is a dict:

```python
from ihub_semantic import retrieval, store

model = store.published_model()                       # or store.draft_model(cs_id)
docs = retrieval.documents(model, tables=[])          # tables=[]: catalog objects only
licenses = next(d for d in docs if d["ref"] == "dataset:licenses")
licenses.keys()   # ref, kind, label, domains, text, names
```

The `ref` says what the card is about: `dataset:licenses`, `dataset:licenses/fields/state`,
`value_mapping:us_states`, `technical:PRODUCER_LICENSES` (a source table). `cards.py` writes the text:

| Kind | Written by | What the card says |
| --- | --- | --- |
| dataset | `cards.card` | name and label, description, what one row means, key, its fields one per line with their codes, relationships, synonyms, example questions |
| field | `cards.field_card` | dataset and field, description, type, the stored codes of its value mapping, synonyms, examples |
| value mapping | `cards.mapping_cards` | each label with its stored codes and synonyms, the fields that use it |
| metric, relationship, concept, domain, verified query, test | `cards.card` | what an author wrote about it, in a fixed order |
| source table | `cards.table_cards` | table name, key, columns with types, foreign keys |

A card is cut nowhere. A source table or value mapping longer than `TABLE_CARD_CHARS` (8,000 characters, the
embedding input) is told in **parts**: each part names the object, its place among the parts and its key, and
is a card of its own. The first part's id is the object's ref; later parts' ids are the ref, a NUL and the
part number (`technical:WIDE_TABLE\x002`). A search answers with the object once, by its best part.

What a card is called, what it says and its example questions are weighted differently by word search, so a
card is searched in three parts. `cards.search_parts(text, names)` splits it:

| Part | Holds | Weight |
| --- | --- | --- |
| names | the object's label and name, and its synonyms (`Also called:` lines) | 3 |
| body | everything else the card says | 1 |
| examples | its example questions (`Example questions:` lines) | 2 |

An embedding always reads the whole text.

Cards are made once per model content and source schema revision, not per request: a model is named by a
digest of its content (`retrieval.model_key`) and the tables by the saved snapshot's revision
(`retrieval.tables_key`). Built lists are kept for the four most recent models; table cards are shared by every
model and draft.

> Notebook 1, sections 1 and 2, lists the cards of a catalog by kind and prints one of each.

## 3. The two indexes

### Words

Text is read into words by `ihub_retrieval.analysis`, the same way for a card and for a question, in the
application, so every database holds the same words:

1. Unicode is folded (NFKC), accents are dropped and case is folded.
2. A possessive `'s` is dropped.
3. An identifier is read in its parts and, in a card, whole as well: `termination_date`,
   `terminationDate` and `TerminationDate` read `termination date`, and a card also holds
   `terminationdate`.
4. Each word is stemmed by the Snowball English stemmer: `licenses`, `License` and `licensing` are `licens`.
5. Stop words (`the`, `of`, `show`, `list`, …: `analysis.STOP_WORDS`) are left out of questions, never out of
   cards.

```python
from ihub_retrieval import analysis

analysis.indexed("TerminationDate of each LOA")   # 'termin date terminationdate of each loa'
list(analysis.asked("Show me the licences"))      # ['licenc']
```

A card's three parts, read this way, are kept once under a digest of the three (`Document.word_key`), so equal
text is indexed once however many drafts hold it. The index (`ihub_core.TextIndex`) answers three things:

- `statistics(words)`: how many texts it holds (`N`), the average length of each part, and how many texts
  hold each word;
- `candidates(word, …)`: a word's best texts, at most `WORD_CANDIDATES` (200);
- `counts(words, keys)`: for each text, the length of each part and how often each word is in each part.
  BM25F is computed from these counts (section 5).

Where it is kept depends on `CATALOG_STORE` (`storage.fulltext`): SQLite FTS5 in `search.db`, a generated
`tsvector` under a GIN index in PostgreSQL, a full-text index read with `CONTAINSTABLE` in SQL Server and Azure
SQL. No database stems or drops stop words: each is told to index the words as given. A server answers word
searches from a copy of the index in its memory (`fulltext.Mirror`), filled at start, written with the store and
following what other instances write, bounded by `CATALOG_SEARCH_MEMORY_MB` (256 MB by default). Read and write
the index through `fulltext.current()`, so the copy stays what the store holds.

The indexer writes the words of every card. A search that meets texts the index lacks writes up to
`INLINE_WORDS` (256) of them itself; past that, it reads up to `READ_LIMIT` (2,000) of them to score them,
and leaves out the rest with a warning (section 9).

### Vectors

A vector is stored under the **SHA-256 of the card's text** (`ihub_retrieval.fingerprint`), in one collection
per embedding endpoint and model:

```python
from ihub_retrieval import collection_name, fingerprint

collection_name(services.embedding_namespace, services.embedder.model_id)   # 'retrieval-<sha256>'
fingerprint(card_text)
```

Every domain, kind filter, draft and published version shares that collection: equal text is embedded once, a
draft edit adds a vector for each changed card beside the published one, and publishing embeds nothing new.
Embedding input is cut to `MAX_EMBED_CHARS` (8,000 characters); the fingerprint covers the whole text. The app
keeps vectors in `vectors/` under the data directory (`ihub_vectorstore.NumpyVectorStore`).

In a server, `indexing.Indexer` embeds in a background thread: the published catalog, each open change set's
draft and the source tables, shortly after each catalog change and every ten minutes. A search embeds at most
`INLINE_LIMIT` (16) missing cards itself, so a just-edited draft is found by vectors at once. It matches the
others by words, says so in a warning, and nudges the indexer. Without an indexer (a library caller, a test) a
search embeds whatever it lacks.

> Notebook 1, sections 3 to 5: how a sentence is read, what the index counts of a card, how rare each word is,
> and a card's vector and collection.

## 4. Scope: which cards one search may see

`retrieval.search(model, question, domain=, kinds=, anchor=, limit=, cap=30)` chooses what it may see before
anything is ranked:

- **The model** is the published model or a change set's draft (`store.draft_model(cs_id)`). Its cards are the
  scope; the cards of other drafts are in the same indexes and are not seen.
- **`domain`** keeps that domain's cards and cards with no domain. A source table belongs to the domains of the
  datasets that read it: every table is seen except those read only by other domains' datasets. `None` sees
  every domain.
- **`kinds`** keeps cards of these kinds (`"technical"` for source tables). Ask's dataset ranking searches
  `routing.ROUTING_KINDS`; its verified-query step searches `["verified_query"]`; the assistant searches every
  kind.
- **`anchor`**, the object a person is working on, is always in scope and never returned.
- **`limit`** is how many hits to return, at most `cap`.

A scope is a set of marks over the model's indexed cards (`ihub_retrieval.Scope`), kept with them for the 16
most recent domain and kind combinations, so choosing one costs nothing per request.

> Notebook 1, sections 6 and 7: how many cards each domain and kind filter sees, and what a change set's draft
> changes.

## 5. Query time, stage by stage

`ihub_semantic.retrieval.search` builds the scope and calls `ihub_retrieval.search`. These are its stages. The
numbers in the examples come from notebook 2 on the licensing sample, for *active licenses in Ohio with their
termination date*.

### Stage 1: terms

`spelled(query)` reads the question into terms (section 3) and drops stop words: *in*, *with*, *their*. A term
no card holds, of four letters or more (`spelling.MIN_LENGTH`) and without digits, is looked up as a possible
misspelling (`ihub_retrieval.spelling`): the index offers up to `NEAR_WORDS` (16) words that share three-letter
runs with it, and the nearest within one edit (two for eight letters or more) is searched in its place. A
corrected term counts for `CORRECTED` (0.7). At most `CORRECTED_WORDS` (4) unknown words of one question are
looked up. A misspelling that breaks every three-letter run (*atcive*) is not corrected; a word rightly absent
from the catalog that is one edit from another (*contact*, *contract*) is searched as that other.

Each term has a **rarity**, BM25's `ln(1 + (N - n + 0.5) / (n + 0.5))`, where `n` of the index's `N` texts hold
it. It is the most one card can score by that term:

| Term | Texts that hold it (of 41) | Rarity |
| --- | --- | --- |
| `licens` | 24 | 0.539 |
| `activ` | 7 | 1.723 |
| `date` | 4 | 2.234 |

### Stage 2: the word ranking (BM25F)

For each term the index offers its best `WORD_CANDIDATES` (200) texts, so a common word cannot crowd out a
rare one. Each candidate in scope is scored by BM25F (`ihub_retrieval.ranking`), the same function on every
database:

```
for each term t of the question:
    tf  = Σ over parts p of  count(t, p) × weight[p] / (1 - b[p] + b[p] × len(p) / avglen(p))
    add rarity(t) × tf / (k1 + tf)

weight = (names 3, body 1, examples 2)    b = (0.5, 0.75, 0.5)    k1 = 1.2
```

- A part's weight says how much an occurrence there counts.
- `b` says how much a long part counts each occurrence for less: fully at 1, not at all at 0.
- `tf / (k1 + tf)` saturates: a second occurrence adds less than the first, and no term adds more than its rarity.

For `dataset:licenses`, the term `date` is once in the body (113 words, average 28.76) and once in the
examples (19 words, average 18.33):

```
body:      1 × 1 / (1 - 0.75 + 0.75 × 113 / 28.76) = 0.3128
examples:  1 × 2 / (1 - 0.5  + 0.5  × 19 / 18.33)  = 1.964
tf = 2.277 → 2.277 / (1.2 + 2.277) = 0.683 → × rarity 2.234 = 1.526
```

Summed over the five terms the card scores 4.531, the best word score. Notebook 2 redoes this for the top card
of any question and asserts it equals `ranking.score_counts`. The weights were fitted on labelled questions
(`tools/fit_search.py`, section 8).

### Stage 3: the vector ranking

The question is embedded (`purpose="query"`) and the vector store returns the nearest cards in scope by
**cosine**, at most the window (below). Only cards above `VECTOR_FLOOR` (0.15) take part in the fusion: nearly
every card is a little like any question, and those would each get a share. If the embedding fails, the search
continues by words with a warning.

### Stage 4: the anchor ranking (the assistant)

With an anchor, a third ranking orders the cards by likeness to it: by the anchor's stored vector, or, without
vectors, by the words of its label. It joins the fusion at weight 0.5 (`anchor_weight`), so it favours cards
like the object being worked on without outranking what the person asked.

### Stage 5: fusion

A BM25F score and a cosine are not on one scale, so the rankings are combined by **place**: reciprocal rank
fusion (Cormack, Clarke and Buettcher, 2009). A card at place `r` of a ranking gets `weight / (FUSION_K + r)`
from it, `FUSION_K` being 60, and its score is the sum:

```
dataset:licenses                          words 1st, vectors 2nd:  1/(60+1) + 1/(60+2) = 0.032522
dataset:licenses/fields/termination_date  words 2nd, vectors 1st:  1/(60+2) + 1/(60+1) = 0.032522
```

The constant keeps the first places from outweighing agreement: a card both rankings place well beats one only
one ranking places first. Each ranking gives the fusion only its best `RANK_WINDOW` (200, or four times the
limit when that is more) cards.

### Stage 6: hits

The best fused cards are kept, one per object (parts of a table or value mapping merged into their best), and
`limit` are returned. Each hit has its fused `score`, its own `lexical_score` (BM25F, to four significant
digits) and `vector_score` (cosine), read for it even when only one ranking brought it in, and the first 1,200
characters of its card as `summary`:

```python
hit = {"ref": "dataset:licenses", "kind": "dataset", "label": "Licenses", "domains": ["producer_licensing"],
       "summary": "Dataset Licenses (licenses)\nProducer licenses as …", "score": 0.032522,
       "lexical_score": 4.531, "vector_score": 0.6052}
```

`mode` is `hybrid` when vectors took part and `lexical` otherwise; `warnings` lists what limited the search.

### Every stage at once: `explain=True`

`retrieval.search(..., explain=True)` adds `stages`, what each stage produced, without changing a hit or a
score:

```python
found = retrieval.search(model, "active licenses in Ohio", explain=True)
stages = found["stages"]
stages["terms"]    # written, term, corrected, weight, holders, rarity
stages["words"]    # rank, ref, kind, label, part, score, lengths, counts
stages["vectors"]  # rank, ref, …, cosine, kept (above the floor)
stages["fused"]    # rank, ref, …, score, ranks, shares, outcome: hit, part, anchor, cut or below
```

Each ranking holds at most the window, so the size of `stages` does not grow with the catalog. Stages are not
recorded in runs and not served over HTTP. The fields are listed in
[Explaining a search](../packages/ihub-retrieval/README.md#explaining-a-search).

### The constants

| Constant | Value | What it bounds | Where |
| --- | --- | --- | --- |
| `WORD_CANDIDATES` | 200 | texts the index offers per word | `ihub_retrieval` |
| `ENOUGH` | 0.9 | share of a word's candidates that must be in scope before the index is asked for more | `ihub_retrieval` |
| `NEAR_WORDS`, `CORRECTED_WORDS`, `CORRECTED` | 16, 4, 0.7 | spelling correction | `ihub_retrieval` |
| `WEIGHTS` | names 3, body 1, examples 2; `b` 0.5, 0.75, 0.5; `k1` 1.2 | BM25F | `ihub_retrieval.ranking` |
| `VECTOR_FLOOR` | 0.15 | cosine a card needs to take part | `ihub_retrieval` |
| `RANK_WINDOW` | 200 (or 4 × limit) | cards each ranking gives the fusion | `ihub_retrieval` |
| `FUSION_K` | 60 | reciprocal rank fusion | `ihub_retrieval` |
| `anchor_weight` | 0.5 | weight of the anchor ranking | `ihub_retrieval.search` |
| `INLINE_LIMIT` | 16 | cards a search embeds itself when an indexer runs | `ihub_semantic.retrieval` |
| `INLINE_WORDS`, `READ_LIMIT` | 256, 2,000 | texts a search writes to, or reads beside, the word index | `ihub_retrieval` |
| `cap` | 30 | hits one search returns | `ihub_semantic.retrieval.search` |

> Notebook 2 shows every stage for a question of your choice, checks the BM25F, cosine and fusion arithmetic
> by hand, and repeats the search by words only, misspelt and anchored.

## 6. After the search: what decides what the model reads

### Verified queries (Ask)

`studio.consumption.select_recipe` runs first. A question that is one of an approved verified query's wordings
(ignoring case, spacing and a closing question mark) runs that query's SQL without the planner. Otherwise a
search of the verified queries' cards (`kinds=["verified_query"]`, ten at most) finds close ones: a query is
suggested when its wording shares at least two content words with the question and covers most of its own
(`MIN_COVERAGE`, 60%) or most of both (`MIN_OVERLAP`, 75%), or when its cosine with the question is at least
`MIN_VECTOR` (0.5). Up to `MAX_SUGGESTIONS` (3) are offered, and the person confirms one or asks for the question
to be planned. The run records a *Match verified queries* step.

### Dataset ranking (Ask)

`routing.rank_datasets(question, model, domain)` chooses the dataset a question is about. It makes **one
search** over `ROUTING_KINDS` (datasets, fields, metrics, value mappings, relationships, concepts), with
`limit` and `cap` up to `ROUTING_HITS` (200), and credits each hit to the datasets it leads to
(`routing.targets`):

| Card | Credited to |
| --- | --- |
| dataset, field | its dataset |
| metric | the dataset it is computed over |
| value mapping | the datasets with a field that uses it |
| relationship | both sides, each at half its scores (`CREDIT`) |
| concept | what its bindings lead to |

Each dataset keeps its best credited word score and its best vector score. Its score is

```
mean( best word score / best word score of any dataset,
      best vector score / best vector score of any dataset )     (each part only when it exists)
```

so the strongest dataset scores 1. Datasets within `DATASET_TIE_MARGIN` (10%) of the best are tied, and a tie
goes to the dataset the question names earliest. With no match at all, the dataset the question names, then the
domain's dataset for bare identifiers, then the first dataset is used, and `reason` says so. The best
`CANDIDATES` (50) datasets are returned with their scores and `via`, the card that matched each best.

### The catalog context (Ask)

`cards.planner_context(model, domain, ranked, today, question=, matched=)` writes what the planner is told,
within `PLANNER_CONTEXT_TOKENS` (6,000, at about four characters a token):

1. The date, the domain's description, its rule for bare identifiers and its instructions.
2. **Values the question names**, found in the value mappings, with the stored codes to filter on.
3. The best `FULL_DATASETS` (4) datasets of the ranking described in full: every field with its type,
   description, codes and synonyms. Fewer are described in full when they would take more than their share of
   the room. A dataset too large alone keeps its key and the fields the question names in full, and lists the
   rest briefly.
4. The other datasets, one line each; then relationships, metrics and concepts, the ones the search matched
   first. Each list ends by saying how many it left out.

Nothing is cut part way: what does not fit is left out whole and counted.

### The planner's prompt (Ask)

`planner.plan_llm` sends a system prompt (the typed query schema and the planning rules) and one user message:
the catalog context, up to five of the domain's tests as examples of questions and the operations they expect, earlier turns of the conversation within the
history budget, and the question. The model answers with a typed query as JSON. The compiler checks it, and a
plan that fails to parse or compile is sent back once with the error. The model may decline a question the
datasets cannot answer.

### The modeling assistant's context

`assistant.build_context` (in `assistant_context.build`) assembles sections in priority order:

| Priority | Section |
| --- | --- |
| 1 | the current user (required) |
| 2 | the selection's definition, a reported issue or the query workbench (required) |
| 3 | the change set's proposals about what the turn concerns, a count of the others, and open questions |
| 4 | the selection's required dependencies, and the datasets of the tables the turn's query names (required) |
| 5 | decisions recorded about the selection |
| 6 | the domain's instructions |
| 7 | **catalog candidates**, then an overview of the datasets |

**What is named is looked up, not ranked.** A search of a long query's words can leave out a table the query
reads: a four-table join pasted into the chat was ranked as 449 characters of words, and the fourth table came
14th. So the turn's query (the workbench's SQL, or the query in one of the last `SQL_TURNS` (3) user messages:
a fenced block, or the text from the first line that starts with `SELECT` or `WITH`) is parsed without the
source (`extract.tables_named`), and for the first `NAMED_TABLES` (12) tables the dataset each is bound to goes
in as a required section, "Named in your SQL <ref>", with the relationships already between those datasets. A
dataset larger than `NAMED_WHOLE_CHARS` starts with its key, its join fields and the fields the query names,
and all of them shrink with the dependencies. Tables with no dataset are told from the saved schema (name, key,
column count) with no source round trip, and tables past the twelfth by name. A sentence that happens to parse
as SQL names nothing the catalog or the saved schema knows, and is not taken for a query.

**Catalog candidates** come from `retrieval.search(model, message, domain=, anchor=<selection>, limit=30)`.
`assistant_context.grouped` turns the hits into at most `CANDIDATES` (8) candidates, **one an object**: a
dataset, its fields and the source table it reads share one slot, told by the dataset's own card when the search
found it and by the best hit otherwise, with the other hits named in `also_matched`. An object the prompt
already holds (the selection, a required dependency, a named dataset) is left out with every card of it. The
count is not raised for a long message: every candidate is paid for on each model call of the turn, and a higher
count still guarantees nothing about a table the message names, which the lookup above does.

**Proposals.** The change set's proposals about what the turn concerns (what the sections above hold and what
the search found) are told in full, the newest `PROPOSALS` (20) of them (`store.proposals_about`). The others
are counted by status and by element in one section that points at `get_element`, which returns an element's
draft with the proposals about it. A turn that concerns nothing in particular ("check my edits") is about the
change set and gets its newest 20.

Required sections always go in, shortened level by level when too large (`LEVELS`: whole, key
fields, names only, counts only). Optional sections are added in priority order while the estimate stays under
the soft limit, and the rest are listed as omitted. The result's `parts` says, for every section considered, its
size and whether it went in.

When the assistant needs more, it calls the **`search_catalog`** tool: the same search, at most 20 hits, each
with its card text.

### Adding a reranking model

A reranking model (a cross-encoder that reads the question with each card) would sit between the fusion and the
callers: in `ihub_semantic.retrieval.search`, over the fused cards before `found` is cut to `wanted`. To keep to
the rules of this codebase it would:

- be a provider injected through `ai.Services`, as the chat model and the embedder are, and selected in
  `apps/catalog`;
- read a bounded number of cards (the best 50 fused, say), each at most its 8,000 characters, with a time limit,
  and fall back to the fused order when it fails;
- go through the semantic accountant like every model call;
- be measured on `evaluate_search` and `test_search_relevance.py` against the fused order before it is turned
  on.

> Notebook 3 shows each of these for a question and a selection, and checks the dataset scores and the
> assistant's candidates against the code.

## 7. Watching it in a running server

Every answer and assistant turn is recorded as a run (`ihub_semantic.runlog`, `runs.db`). Open **Agent runs** in
the UI, or `GET /api/runs` and `GET /api/runs/{id}`. The steps that concern retrieval:

| Step | What it holds |
| --- | --- |
| Match verified queries | whether a verified query matched, and the suggestions |
| Rank datasets | the chosen dataset |
| Search | the question, the warnings, any spelling corrections, and every hit with its fused, word and vector scores |
| Gathering context (assistant) | each section considered, its size, whether it went in |
| Model call (Ask), Thinking (assistant) | the system prompt and messages as sent, and the reply |

A run keeps the hits, not the stages. To see the stages of a search a server made, run the same question in
notebook 2 with `CATALOG = "configured"` and the same change set and domain. The word ranking is the server's.
The vector ranking is too with `USE_CONFIGURED_MODELS = True`; with the stand-in it is not, so the fused order can
differ. A server with no embedding model searches by words alone, and `dense=False` gives its hits exactly.

The indexes' state: `GET /api/status` (`index`: documents, indexed, pending, the last sync) and
`uv run catalog index status`, which embeds nothing. `catalog index rebuild` indexes what is missing and removes
what nothing uses; `catalog index reset` deletes the index and builds it again.

## 8. The notebooks

Open them with JupyterLab, from the workspace root:

```bash
uv run --group notebooks jupyter lab docs/notebooks
```

Each notebook's parameter cell (tagged `parameters`, after `import lab`) chooses what it opens:

| Parameter | Choices |
| --- | --- |
| `CATALOG` | `"sample:licensing"` (seeded into a store of the notebook's own, with change sets), `"sample:clinvar"`, `"sample:scale"` (59 source tables), or `"configured"`: the catalog `.env` names |
| `CHANGE_SET` | `None` for the published catalog, or a change set id, as the UI's change set selector chooses. `lab.SAMPLE_DRAFT` makes a draft in the licensing sample that describes the license number as a permit number |
| `DOMAIN` | `None`, or a domain's name |
| `USE_CONFIGURED_MODELS` | `False` (default): offline stand-ins. `True`: the embedding and chat models `.env` selects |

Change them and run all cells again (Kernel ▸ Restart and run all): the library reads its settings once per
process, so `lab.open` asks for a fresh kernel when it was imported before.

What the notebooks do to keep your work safe:

- **Their own state.** `lab.open` points the library at a temporary directory before it is imported, so
  everything a notebook writes (the sample's store, runs, usage, its word index and vectors) goes there and is
  removed when the kernel stops.
- **A configured catalog is only read.** `"configured"` copies the published model, a change set's draft and the
  saved source schema out of your store in a separate process (`python docs/notebooks/lab.py export`) that
  refuses every statement that could change a database. Your source database is not contacted. The store's word
  index is copied too, read without writing (`storage.fulltext.records()`), so a card's word score in the
  notebook is the one your server computes; a card the index lacks is added to the copy only. The assistant's
  sections that come from the store (proposals, questions, decisions) are empty in this mode.
- **Offline by default.** Without the switch, vectors come from a stand-in: latent semantic analysis (TF-IDF
  and truncated SVD) fitted on the catalog's cards. Its cosines are not a real model's, so the vector ranking
  differs from production; the word ranking, the fusion and everything after it are the real code. The chat
  model is a stand-in that answers with the rule-based planner's plan and keeps each request, so the prompt is
  shown exactly as a real model would receive it.
- **The models switch.** `USE_CONFIGURED_MODELS = True` sends card texts and questions to the provider `.env`
  selects. On a configured catalog the app's own vectors are read and new ones are written only to the
  notebook's directory; `lab.open` stops before embedding more than `embed_limit` (500) cards unless you raise
  it.

The committed notebooks hold the outputs of the licensing sample, offline. `apps/catalog/tests/test_notebooks.py`
runs them in the suite and refuses a committed notebook whose parameters name another catalog or turn the models
on. Refresh the saved outputs after a change that alters them:

```bash
uv run tools/notebooks.py --write
```

## 9. Measuring and tuning

| Tool | What it does |
| --- | --- |
| `uv run python -m ihub_semantic.evaluate_search` | ranks labelled questions over the licensing and ClinVar samples and a generated catalog, by words, with families for typos, plurals, British spelling, filler, word order, capitals and identifier forms; a case passes when an expected card is in the first five hits |
| `packages/ihub-semantic/tests/test_search_relevance.py` | holds those numbers as the bar a change to word search must meet |
| `uv run tools/fit_search.py` | fits the BM25F weights on the labelled questions, judged on catalogs they were not chosen on |
| `uv run tools/scale_words.py` | measures building and searching the word index at a generated catalog's size, on SQLite or a test server |
| `apps/catalog/tests/test_routing_cases.py` | dataset ranking on labelled questions |

Changes that grow with tables, columns or catalog elements need a scale check, recorded in
[Designing for production scale](scale.md).

## 10. Failure modes and warnings

| Warning or symptom | Cause | What the search does |
| --- | --- | --- |
| *Search index is still building; some definitions were matched by words only.* | cards without a vector, more than a search embeds itself | finds them by words; nudges the indexer |
| *Search index is still building; some definitions were not searched yet.* | more texts missing from the word index than a search reads | leaves them out; the indexer writes them |
| *Embedding retrieval unavailable (…); used lexical search.* | the embedding provider failed | ranks by words alone (`mode` is `lexical`) |
| *The source schema is still being read. …* | the first schema snapshot is not ready | searches catalog objects only |
| *Source discovery is unavailable. …* | the source could not be read | searches catalog objects only, for 60 seconds before asking again |
| A misspelt word is searched as written | it shares no three-letter run with the right word, is under four letters, or holds a digit | the word matches nothing |
| A word is searched as another word | it is absent from the catalog and one edit from a word that is not | add the word as a synonym where it belongs |
| No hits | the question is stop words only, or nothing in scope holds its words or is near it | returns an empty list |

## 11. Where to change what

| To change | Edit | Tests |
| --- | --- | --- |
| What a card says | `ihub_semantic.cards` | `packages/ihub-semantic/tests/test_cards.py`, `test_search_relevance.py` |
| How text becomes words | `ihub_retrieval.analysis` (raise `ANALYSIS` so every text is indexed anew) | `packages/ihub-retrieval/tests/test_analysis.py`, `test_search_relevance.py` |
| BM25F weights | `ihub_retrieval.ranking.Weights`, after `tools/fit_search.py` | `test_ranking.py`, `test_search_relevance.py` |
| Spelling correction | `ihub_retrieval.spelling` | `test_spelling.py` |
| Fusion, window, floor | `ihub_retrieval` constants | `packages/ihub-retrieval/tests/test_retrieval.py`, `test_explain.py` |
| Where the word index is kept | `ihub_semantic.storage.fulltext` only | `packages/ihub-semantic/tests/test_fulltext.py`, `test_storage.py`, on each server |
| Scope and stages | `ihub_semantic.retrieval` | `packages/ihub-semantic/tests/test_search_stages.py`, `apps/catalog/tests/test_indexing.py` |
| Dataset ranking | `ihub_semantic.routing` | `apps/catalog/tests/test_routing.py`, `test_routing_cases.py` |
| Planner context and prompt | `cards.planner_context`, `planner.plan_llm` | `apps/catalog/tests/test_planner.py`, `test_cards.py` |
| Assistant context | `ihub_semantic.assistant_context` | `apps/catalog/tests/test_assistant_authoring.py` |
| Behaviour at production size | the change, with a line in `docs/scale.md` | `apps/catalog/tests/test_scale.py` |
| The notebooks | `docs/notebooks/lab.py`, the notebooks | `apps/catalog/tests/test_lab.py`, `test_notebooks.py` |

Run `uv run tools/check.py` before committing, and refresh the notebooks' outputs when a change alters them.
