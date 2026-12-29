# ihub-fastembed

An embedding model that runs inside the app's own process, selected as
`fastembed:<model>`. It is for a deployment that reaches no embedding API: a
person who works on a GitHub Copilot subscription, which offers chat models and
no embedding model, or a server that may send no catalog text outside.

An *embedding model* turns a text into a list of numbers so that texts with a
similar meaning get similar numbers. Search uses it to find a card that shares
no word with the question ("where an agent lives" finds the *home state* field).
Without one, search finds cards by their words alone.

The model is an open one in the ONNX format, run on the CPU by the
[`fastembed`](https://github.com/qdrant/fastembed) library, without PyTorch and
without a GPU. No key is needed, a call costs nothing, and no text leaves the
machine.

```sh
IHUB_EMBEDDING_MODEL=fastembed:bge-small-en-v1.5 uv run catalog serve
```

The embedding model is the deployment's setting, set by whoever configures it.
It is chosen apart from the chat model: an `openai:<model>` embedder, or one
from a plug-in of your own, works with a Copilot chat model just as this one
does.

## Settings

| Setting | Meaning |
|---|---|
| `IHUB_EMBEDDING_MODEL=fastembed:<model>` | The model, by the name fastembed knows it by, with or without its owner: `bge-small-en-v1.5` or `BAAI/bge-small-en-v1.5`. `fastembed:default` is the model below. |
| `FASTEMBED_CACHE_PATH` | The directory that keeps the model's files. Default `~/.cache/ihub-fastembed`. |
| `FASTEMBED_OFFLINE=1` | Read the files from that directory and never download. `HF_HUB_OFFLINE=1` means the same. |
| `FASTEMBED_THREADS` | Cores the model computes on. Default 4, or fewer on a smaller machine, so a server keeps answering while it embeds. |
| `FASTEMBED_BATCH` | Texts the model reads at once. Default 32. |
| `FASTEMBED_WINDOW_TOKENS` | The longest piece of a text the model reads at once. Default 512. |

The files are downloaded from Hugging Face the first time a text is embedded,
67 MB for the default model. `HF_ENDPOINT` names a mirror. For a machine
without the internet, fetch them where there is one and copy the directory:

```sh
uv run python -m ihub_fastembed --fetch bge-small-en-v1.5 --to ./models
uv run python -m ihub_fastembed          # the models fastembed has, smallest first
```

A model that is not there when it is needed is an `UnavailableError` that names
the directory. Search then answers by words and says so.

## What the app is told

- `namespace` is `fastembed`: the vectors of a model inside the process depend
  on the model alone, so every deployment of one model shares one collection
  name. A change of model starts a new collection, and the old one stays on
  disk until it is pruned.
- Usage counts the tokens the model read, by the model's own tokenizer
  (`counting_method` is `tokenizer`), and the price is zero, so a run on this
  embedder is a priced run and a cost cap needs no entry in the profiles file.
- A question and a text get the words a model was trained to read before them
  (`PREFIXES`): `search_query: ` and `search_document: ` for the Nomic models,
  an instruction before the question for the BGE and Arctic models. The app
  says which a text is with `purpose`.

## Long texts

These models read 512 tokens of a text, about 2,000 characters, and fastembed
cuts what is past that without a word. The app sends cards of up to 8,000
characters, so the later columns of a wide table would be found by word and
never by meaning. A longer text is therefore read in windows of at most
`FASTEMBED_WINDOW_TOKENS`, each ending at a line where it can, and its vector
is the mean of the windows' vectors by their tokens, at unit length. Tokens
count every window.

The window also bounds memory. A model that accepts 8,192 tokens takes memory
with the square of what it reads at once: `nomic-embed-text-v1.5-Q` peaked at
3.4 GB on the cards of the scale fixture read whole, and at 0.8 GB in windows.

One vector for a long card is still one vector: a single column among a
hundred moves it little. Such a column is found by its words.

## Choosing a model

`bge-small-en-v1.5` is the default. Measured on 2026-12-26 on this workspace's
catalogs (a 16-core laptop, four threads, a test suite running beside it):

| Search by | Reworded questions found (34) | Labelled questions found (422) | Cards a second | Peak memory | Download | Numbers a text |
|---|---|---|---|---|---|---|
| words alone | 21% | 100% | | | | |
| `bge-small-en-v1.5` | 71% | 95.7% | 60 | 0.45 GB | 67 MB | 384 |
| `nomic-embed-text-v1.5-Q` | 71% | 98.1% | 32 | 0.77 GB | 130 MB | 768 |
| `jina-embeddings-v2-small-en` | 68% | 91.9% | | | 120 MB | 512 |
| `snowflake-arctic-embed-xs` | 65% | 92.9% | | | 90 MB | 384 |
| `snowflake-arctic-embed-s` | 59% | 96.0% | | | 130 MB | 384 |
| `all-MiniLM-L6-v2` | 59% | 89.3% | | | 90 MB | 384 |
| `openai:text-embedding-3-small` (an API, for comparison) | 76% | 95.0% | | | | 1,536 |

*Reworded questions* are 34 questions about the licensing and ClinVar samples
written to share no word with the card that answers them, such as "which
laboratory reported the finding" for the *submitter* field. *Labelled
questions* are the 422 cases of `ihub_semantic.evaluate_search`, which words
alone answer in full. Found means the card is among the first five. With 34
questions one question is three points, so the first two rows and the API are
not told apart by this.

Every labelled question that `bge-small-en-v1.5` loses is a lookup by a
generated name in the scale fixture (`HrClaim00042` among sixty tables named
alike). The OpenAI model loses the same family, so that is how a search by
words and meaning together ranks such names, not this model. The Nomic model
keeps those and loses a few plain questions and misspelt ones, at half the
speed and twice the vector.

At the reference scale of [Designing for production scale](../../docs/scale.md),
18,517 cards, the default model built the whole index in 5.9 minutes on four
cores with the process at 0.54 GB at most, and embeds a question in 4 to 5 ms.
A process that has loaded it holds 0.24 GB more than one that has not.

All of these models read English. For catalogs in other languages fastembed has
multilingual models, such as `intfloat/multilingual-e5-large` (2.2 GB).

## Verification

```sh
uv run --frozen pytest packages/ihub-fastembed
```

The tests run against a stand-in for the model with a real tokenizer built in
the test, and download nothing.
