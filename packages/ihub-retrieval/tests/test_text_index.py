"""The SQLite word index does what every word index does (`ihub_retrieval.testing`)."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from ihub_retrieval import Fts5Index
from ihub_retrieval.testing import RECORDS, TextIndexChecks, read


class TestFts5InMemory(TextIndexChecks):
    @pytest.fixture
    def index(self):
        return Fts5Index()


class TestFts5InAFile(TextIndexChecks):
    @pytest.fixture
    def index(self, tmp_path):
        return Fts5Index(tmp_path / "search.db")

    def test_the_file_is_read_by_the_next_index_opened_on_it(self, tmp_path):
        Fts5Index(tmp_path / "kept.db").add(RECORDS)
        again = Fts5Index(tmp_path / "kept.db")
        assert again.count() == 5 and set(again.candidates(["produc"], 5)[0]) == {"licenses", "producers"}

    def test_searches_and_writes_run_side_by_side(self, index):
        index.add(RECORDS)

        def work(n):
            if n % 5 == 0:
                index.add([read(f"new{n}", f"New {n}", "producer licenses")])
            return len(index.candidates(["licens"], 500)[0])

        with ThreadPoolExecutor(8) as pool:
            counts = list(pool.map(work, range(60)))
        assert min(counts) >= 3 and index.count() == 5 + 12


def test_unsettled_is_empty_where_the_index_is_written_with_the_record():
    index = Fts5Index()
    index.add(RECORDS)
    assert index.unsettled() == set()


def test_the_index_held_in_memory_says_what_to_install_without_numpy(monkeypatch):
    import sys
    from ihub_core import MissingDependencyError
    from ihub_retrieval import MemoryIndex
    monkeypatch.setitem(sys.modules, "numpy", None)
    with pytest.raises(MissingDependencyError, match="numpy"):
        MemoryIndex()
