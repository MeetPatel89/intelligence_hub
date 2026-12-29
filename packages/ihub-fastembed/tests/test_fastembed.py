"""The in-process embedder against a stand-in for the model: no test downloads one."""
import asyncio
import math
from types import SimpleNamespace

import pytest
from tokenizers import Tokenizer, models, pre_tokenizers, processors

from ihub_core import InvalidRequestError, UnavailableError
from ihub_fastembed import DEFAULT, FastEmbedder, _resolve
from ihub_providers import create_embedder
import ihub_fastembed


def tokenizer(limit):
    """Words and punctuation as tokens between the two marks a model adds, cut and padded as fastembed's is."""
    made = Tokenizer(models.WordLevel({"[UNK]": 0, "[CLS]": 1, "[SEP]": 2, "[PAD]": 3}, unk_token="[UNK]"))
    made.pre_tokenizer = pre_tokenizers.Whitespace()
    made.post_processor = processors.TemplateProcessing(single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 1), ("[SEP]", 2)])
    made.enable_truncation(max_length=limit)
    made.enable_padding(pad_id=3, pad_token="[PAD]")
    return made


class Engine:
    """Answers each text with numbers that say what it was given."""

    def __init__(self, limit=12):
        self.model, self.seen = SimpleNamespace(tokenizer=tokenizer(limit)), []

    def embed(self, texts, batch_size=32):
        self.seen.append((list(texts), batch_size))
        for text in texts:
            yield [float(len(text.split())), float(text.count("a")), 1.0]


def made(model=DEFAULT, limit=12, **options):
    engine, loads = Engine(limit), []

    def loader(*given):
        loads.append(given)
        return engine

    return FastEmbedder(model, loader=loader, **options), engine, loads


def test_one_vector_a_text_with_what_the_model_read():
    client, engine, loads = made(cache_dir="/models", threads=2, offline=True, batch=8)
    assert loads == []  # nothing is loaded before the first text
    result = client.embed(["a b c", "d e"])
    assert result.vectors == ((3.0, 1.0, 1.0), (2.0, 0.0, 1.0))
    # Three and two words, each between the model's two marks; the padding of the shorter text is not read.
    assert result.usage.input_tokens == 9 and result.usage.reported
    assert client.count_texts(["a b c", "d e"]).tokens == 9 and client.count_texts(["a b c"]).method == "tokenizer"
    client.embed(["f"])
    assert loads == [(DEFAULT, "/models", 2, True)]  # once
    assert engine.seen[0] == (["a b c", "d e"], 8)
    assert client.embedding_bytes(["a b c"], "document") == 0
    assert client.model_id == f"fastembed:{DEFAULT}" and client.namespace == "fastembed" and client.max_batch_size == 8
    assert client.profile.prices.input == 0


def test_a_question_and_a_text_get_what_the_model_was_trained_with():
    client, engine, _ = made("nomic-ai/nomic-embed-text-v1.5", limit=32)
    client.embed(["licenses in force"], purpose="query")
    client.embed(["Licenses: one row a license"])
    assert [seen[0] for seen in engine.seen] == [["search_query: licenses in force"],
                                                 ["search_document: Licenses: one row a license"]]
    plain, engine, _ = made("sentence-transformers/all-MiniLM-L6-v2")
    plain.embed(["licenses in force"], purpose="query")
    assert engine.seen[0][0] == ["licenses in force"]
    # The prefix is read too, so it is counted: "search_query", ":" and three words between two marks.
    assert client.count_texts(["licenses in force"], "query").tokens == 7


def test_a_text_past_the_models_limit_is_read_in_windows_and_none_of_it_is_lost():
    client, engine, _ = made(limit=12)
    lines = [f"col{n} a number" for n in range(9)]  # three tokens a line; ten fit a window beside the two marks
    result = client.embed(["\n".join(lines), "short one"])
    windows = engine.seen[0][0]
    assert windows == ["\n".join(lines[0:3]), "\n".join(lines[3:6]), "\n".join(lines[6:9]), "short one"]
    # Each window ends at a line, and the tokens are those of every window with its marks.
    assert result.usage.input_tokens == 3 * (9 + 2) + 4
    # The windows' vectors are (9, 3, 1) each: their mean, at unit length.
    length = math.sqrt(9 * 9 + 3 * 3 + 1)
    assert result.vectors[0] == pytest.approx((9 / length, 3 / length, 1 / length))
    assert result.vectors[1] == (2.0, 0.0, 1.0)
    assert client.count_texts(["\n".join(lines), "short one"]).tokens == result.usage.input_tokens


def test_a_long_line_is_cut_where_the_window_ends():
    client, engine, _ = made(limit=6)
    client.embed(["a b c d e f g h i"])
    assert engine.seen[0][0] == ["a b c d", "e f g h", "i"]


def test_a_window_is_no_longer_than_asked_whatever_the_model_reads():
    client, engine, _ = made(limit=8192, window=16)
    client.embed([" ".join(f"w{n}" for n in range(40))])
    assert [len(text.split()) for text in engine.seen[0][0]] == [14, 14, 12]


def test_missing_files_and_an_unknown_model_say_so():
    def absent(*given):
        raise ValueError("Could not load model from any source")

    client = FastEmbedder(loader=absent, offline=True, cache_dir="/models")
    with pytest.raises(UnavailableError, match="were not found in /models"):
        client.embed(["a"])
    with pytest.raises(UnavailableError, match="could not be downloaded to"):
        FastEmbedder(loader=absent, cache_dir="/models").embed(["a"])
    with pytest.raises(InvalidRequestError, match="no embedding model named nobody/nothing"):
        FastEmbedder("nobody/nothing").embed(["a"])  # refused by name, before anything is fetched
    with pytest.raises(InvalidRequestError, match="Nothing to embed"):
        client.embed([])


def test_a_short_name_is_the_model_fastembed_knows_by_it():
    assert _resolve("bge-small-en-v1.5") == "BAAI/bge-small-en-v1.5" == _resolve("default") == DEFAULT
    assert _resolve("BAAI/bge-base-en-v1.5") == "BAAI/bge-base-en-v1.5"
    assert _resolve("nothing-by-this-name") == "nothing-by-this-name"


def test_selected_by_name_with_its_settings(monkeypatch):
    engine, loads = Engine(), []

    def loader(*given):
        loads.append(given)
        return engine

    monkeypatch.setattr(ihub_fastembed, "_load", loader)
    env = {"FASTEMBED_CACHE_PATH": "/models", "FASTEMBED_THREADS": "3", "FASTEMBED_OFFLINE": "1",
           "FASTEMBED_BATCH": "4", "FASTEMBED_WINDOW_TOKENS": "64"}
    calls = []

    class Telemetry:
        capture_content = False

        def start_call(self, operation, model_id, *, input=None):
            return SimpleNamespace(finish=lambda *, usage=None, output=None, error=None: calls.append(
                (operation, model_id, usage and usage.input_tokens, error)))

    telemetry = Telemetry()
    client = create_embedder("fastembed:bge-small-en-v1.5", env=env, telemetry=telemetry)
    assert isinstance(client, FastEmbedder) and client.model_id == "fastembed:bge-small-en-v1.5"
    assert (client.model, client.max_batch_size, client.window) == (DEFAULT, 4, 64)
    client.embed(["a"])
    assert loads == [(DEFAULT, "/models", 3, True)]
    assert calls == [("embedding", "fastembed:bge-small-en-v1.5", 3, None)]
    with pytest.raises(ValueError, match="FASTEMBED_THREADS must be a positive whole number"):
        create_embedder("fastembed:default", env={"FASTEMBED_THREADS": "many"})


def test_an_async_caller_gets_the_same():
    client, _, _ = made()
    assert asyncio.run(client.aembed(["a b"])).vectors == ((2.0, 1.0, 1.0),)
