"""Request paths stay bounded on a production-sized source and catalog (docs/scale.md).

The checks run in a fresh process on the generated `small` schema (1,200 tables), or the reference one when
IHUB_SCALE=reference, with a catalog of the reference size published on it. They count work rather than time it:
statements sent to the source, reflection of the whole schema, items and bytes per response, prompt size and
whether a required prompt fits. Each result is keyed by the register ID it enforces. A known violation is a strict
expected failure, so fixing one fails the run until its marker is removed and the register updated.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

if __name__ == "__main__":
    # Run directly, the checks must not reach a provider a developer's .env selects: they use fakes. Under pytest
    # conftest.py clears the same selectors, and the process it starts inherits them.
    for _key in ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL", "LLM_MODEL", "EMBEDDING_MODEL"):
        os.environ[_key] = ""

from ihub_semantic import scale_fixture as sf  # noqa: E402
from ihub_semantic.config import PATHS

PROFILE = os.environ.get("IHUB_SCALE") or "small"
IMPLICIT = 8  # source statements a page load or an edit may send (CATALOG_IMPLICIT_CHECKS)
STOP_AFTER = 200  # statements after which a check stops early: it has already failed
PAGE_ITEMS, PAGE_BYTES = 200, 256 * 1024
# Every check, with the reason it still fails for a known violation (a strict expected failure naming its register
# ID), or None once the violation is fixed and the check must pass. Never delete a fixed check.
CHECKS = {
    "B-0 discovery status": None,
    "B-1 health": None,
    "B-2 validate": None,
    "B-3 data checks": None,
    "B-4 review": None,
    "B-4 publish": None,
    "B-5 technical tables": None,
    "B-6 publish table": None,
    "B-7 assistant tables": None,
    "B-8 assistant context": None,
    "B-9 studio inference": None,
    "B-10 search": None,
    "D-13 profile and key check": None,
    "D-1 routing candidates": None,
    "D-2 search key": None,
    "D-3 search work": None,
    "D-5 table card": None,
    "D-6 planner context": None,
    "D-7 catalog indexes": None,
    "D-8 model reads": None,
    "D-9 list pages": None,
    "D-9 model bytes": None,
    "D-11 validation issues": None,
    "D-12 snapshot memory": None,
    "D-20 store statements": None,
    "D-21 word index": None,
    "D-22 words in memory": None,
    "D-14 studio contracts": None,
    "D-15 conversation history": None,
    "D-24 answer summary": None,
    "D-25 looked-up join key": None,
}


# ---------------------------------------------------------------- in the checked process

class Overrun(RuntimeError):
    pass


class Meter:
    """Statements sent to the source and whole-schema reflection, in the current window."""

    def __init__(self, source):
        import sqlalchemy as sa
        from sqlalchemy.engine.reflection import Inspector

        self.statements: list[str] = []
        self.unbounded: list[str] = []
        self.threads: set[int] | None = None
        meter = self

        def statement(conn, cursor, text, *rest):
            meter.statements.append(text)
            if len(meter.statements) > STOP_AFTER:
                raise Overrun(f"more than {STOP_AFTER} source statements")
        sa.event.listen(source.reader, "before_cursor_execute", statement)
        for name in ("get_table_names", "get_view_names", "get_multi_columns", "get_multi_pk_constraint",
                     "get_multi_foreign_keys", "get_multi_indexes", "get_multi_unique_constraints"):
            original = getattr(Inspector, name)

            def wrapped(self_, *args, _name=name, _original=original, **kwargs):
                names = kwargs.get("filter_names")
                if (meter.threads is None or threading.get_ident() in meter.threads) and \
                        (_name.startswith("get_multi") and (names is None or len(names) > 500)):
                    meter.unbounded.append(_name)
                return _original(self_, *args, **kwargs)
            setattr(Inspector, name, wrapped)

    def reset(self):
        self.statements.clear()
        self.unbounded.clear()


def main():
    from fastapi.testclient import TestClient
    import sqlalchemy as sa
    from ihub_core import ChatResponse, Message, TextPart, ToolCall
    from ihub_core.testing import FakeChatModel
    from ihub_semantic import ai, assistant, cards, config, db, retrieval, routing, seed, store, technical, validation
    from ihub_semantic.sources import SQLiteSource, active_source
    from ihub_semantic.studio.analysis import inspect_query
    from ihub_semantic.studio.inference import infer
    from catalog_api import checking
    from catalog_api.app import app

    source = active_source()
    seed.ensure_seeded()
    began = time.perf_counter()
    tables = source.discover()
    keys = source.foreign_keys()
    elements = sf.catalog_elements(tables, keys)
    sf.publish(elements)
    model = store.published_model()
    setup = {"tables": len(tables), "columns": sum(len(t["columns"]) for t in tables),
             "datasets": len(model.datasets()), "fields": sum(len(d["fields"]) for d in model.datasets()),
             "relationships": len(model.all("relationship")), "tests": len(model.all("test")),
             "seconds": round(time.perf_counter() - began, 1)}
    by_source = {d["source"]: d for d in model.datasets()}
    hub, child = by_source[sf.HUB], by_source[sf.CHILD]
    plain = next(d for d in model.datasets() if 3 < len(d["fields"]) < 20 and not any(
        hub["name"] in (r["from"], r["to"]) for r in model.all("relationship") if d["name"] in (r["from"], r["to"])))
    unmodelled = sorted(t["name"] for t in tables if t["name"] not in by_source)
    late = unmodelled[-1]
    referring = next(k["table"] for k in keys if k["ref_table"] == sf.HUB and k["table"] not in by_source)
    widest = max(tables, key=lambda t: len(t["columns"]))
    meter = Meter(source)
    results: dict[str, dict] = {}
    reviewer = {"X-User": "r.kim", "X-Role": "reviewer"}
    editor = {"X-User": "j.doe", "X-Role": "developer"}

    def check(name, limit=IMPLICIT):
        def run(fn):
            meter.reset()
            meter.threads = {threading.get_ident()} if name == "B-10 search" else None
            try:
                ok, detail = fn()
            except Exception as exc:  # noqa: BLE001 - a failing check reports why
                ok, detail = False, f"{type(exc).__name__}: {str(exc)[:300]}"
            sent = len(meter.statements)
            if limit is not None and sent > limit:
                ok, detail = False, f"{sent} source statements (limit {limit}); {detail}"
            if meter.unbounded:
                ok, detail = False, f"reflected the whole schema ({meter.unbounded[0]}); {detail}"
            results[name] = {"ok": bool(ok), "detail": detail, "statements": sent}
        return run

    with TestClient(app) as client:
        for _ in range(100):  # Let a discovery started at startup finish before counting.
            state = client.get("/api/status").json().get("discovery", {}).get("state")
            if state in (None, "ready", "error"):
                break
            time.sleep(0.1)
        # The checks count what one request does: cards built, bytes serialized, texts indexed. The server's
        # indexer does the same work in the background whenever an edit asks it to, so it is stopped here and
        # its pass is run once in the open.
        indexer = client.app_state["services"].index
        indexer.stop(timeout=120)
        from ihub_semantic import indexing
        indexing.sync(db.source_schema())
        stopped = not any(thread.name == "catalog-indexer" and thread.is_alive() for thread in threading.enumerate())

        @check("B-0 discovery status", limit=None)
        def _():
            found = client.get("/api/status").json().get("discovery")
            return (bool(found) and found.get("state") == "ready" and found.get("tables") == len(tables)
                    and stopped), found

        @check("B-1 health")
        def _():
            r = client.get("/api/health")
            return r.status_code == 200, r.status_code

        @check("B-2 validate")
        def _():
            whole = client.get("/api/validate")
            one = client.get("/api/validate", params={"ref": f"dataset:{plain['name']}"})
            return whole.status_code == one.status_code == 200, (whole.status_code, one.status_code)

        @check("B-3 data checks", limit=20)
        def _():
            issues = validation.validate_data(model, only={child["name"]})
            sql = [s.lower() for s in meter.statements]
            bounded = all(" limit " in s or " top " in s for s in sql)
            correlated = any("(select count(*) from" in s for s in sql)
            return bool(sql) and bounded and not correlated, {"issues": len(issues), "bounded": bounded,
                                                            "correlated": correlated}

        cs = store.create_change_set("Scale review", "j.doe")["id"]
        changed = {**plain, "label": plain["label"] + " (renamed)"}

        @check("B-4 review")
        def _():
            r = client.post("/api/edit", headers=editor, json={
                "cs_id": cs, "kind": "dataset", "element_id": plain["name"], "after": changed})
            assert r.status_code == 200, r.text
            r = client.get(f"/api/changesets/{cs}", headers=reviewer)
            return r.status_code == 200, r.status_code

        @check("B-4 publish", limit=50)
        def _():
            for p in store.list_proposals(cs):
                store.decide_proposal(p["id"], "accept", "r.kim", "reviewer")
            r = client.post(f"/api/changesets/{cs}/publish", headers=reviewer, json={})
            return r.status_code == 200, r.json()

        @check("B-5 technical tables")
        def _():
            r = client.get("/api/technical/tables")
            items = r.json()["tables"]
            found = [t["name"] for t in client.get("/api/technical/tables", params={"q": late}).json()["tables"]]
            detail = client.get(f"/api/technical/tables/{late}")
            return (r.status_code == 200 and len(items) <= PAGE_ITEMS and len(r.content) <= PAGE_BYTES
                    and r.json()["total"] >= len(items) and late in found and detail.status_code == 200), {
                "items": len(items), "bytes": len(r.content), "total": r.json()["total"]}

        @check("B-6 publish table", limit=20)
        def _():
            r = client.post("/api/technical/publish", headers=editor,
                            json={"table": referring, "domain": sf.DOMAIN})
            body = r.json()
            return r.status_code == 200 and bool(body.get("relationships")), {
                "status": r.status_code, "relationships": len(body.get("relationships") or [])}

        @check("B-7 assistant tables")
        def _():
            ctx = assistant.Ctx(None, {"name": "j.doe", "role": "developer"})
            ctx.domain = sf.DOMAIN
            listed = assistant.run_tool("list_source_tables", {"query": late}, ctx)
            described = assistant.run_tool("describe_table", {"table": widest["name"]}, ctx)
            names = [t["name"] for t in listed.get("tables", [])]
            size = len(json.dumps(listed)) + len(json.dumps(described))
            return late in names and described.get("name") == widest["name"] and size <= 2 * PAGE_BYTES, {
                "listed": len(names), "bytes": size, "error": listed.get("error") or described.get("error")}

        @check("B-8 assistant context", limit=None)
        def _():
            built = assistant.build_context({"kind": "dataset", "id": hub["name"]}, None, model,
                                            {"name": "j.doe", "role": "developer"})
            budget = built["budget"]
            return not budget["blocked"], {k: budget[k] for k in ("limit", "required", "used", "blocked")}

        @check("B-9 studio inference")
        def _():
            columns = [c["name"] for c in widest["columns"][:3]]
            sql = f"SELECT {', '.join(columns)} FROM \"{widest['name']}\""
            metadata = source.metadata({widest["name"]})
            analysis = inspect_query(sql, "sqlite", source, metadata)
            reply = ChatResponse(Message.from_text("assistant", '{"observations": []}'))
            fake = FakeChatModel([reply])
            item = {"questions": ["Which rows?"], "sql": sql}
            with ai.use(ai.Services(chat=fake)):
                infer(item, analysis, metadata, {"infer": True, "scope": None, "documentation": ""}, [], [], {})
            sent = len(fake.requests[0].messages[1].text.encode()) if fake.requests else 0
            return 0 < sent <= 32 * 1024, {"payload_bytes": sent}

        @check("D-25 looked-up join key", limit=None)
        def _():
            # A reviewed join keyed by two tables: the hub is matched on a field of the child and one of its parent.
            # Lowering tells it from the child, which gains a looked-up field, without reading the source;
            # validation sends the reviewed SQL and the compiled query once each; and the data checks of the child
            # still read a bounded prefix, so the lookups they do are bounded with it.
            from ihub_semantic.models import normalize
            from ihub_semantic.studio.modeling import Candidates, lower
            from ihub_semantic.studio.verification import verify
            sql = (f'SELECT c.CHILD_ID, p.CODE, h.PARTY_NAME FROM "{sf.PARENT}" p '
                   f'JOIN "{sf.CHILD}" c ON p.PARENT_ID = c.PARENT_ID '
                   f'JOIN "{sf.HUB}" h ON c.STATUS = h.PARTY_TYPE AND p.CODE = h.PARTY_NAME WHERE c.CHILD_ID = 1')
            metadata = source.metadata({sf.PARENT, sf.CHILD, sf.HUB})
            analysis = inspect_query(sql, "sqlite", source, metadata)
            meter.reset()
            candidates = Candidates(model.copy(), child["domain"])
            mode, semantic, _, issues = lower(candidates, analysis, sql, "Which rows?", metadata)
            lowering = len(meter.statements)
            looked_up = [f["name"] for f in candidates.model.dataset(child["name"])["fields"] if not f["expression"]["sql"]]
            query = normalize("verified_query", {"name": "scale_join", "domain": child["domain"], "question": "Which rows?",
                                                 "sql": sql, "dialect": "sqlite", "connection": config.CONNECTION,
                                                 "semantic_query": semantic})
            report = verify(query, candidates.model, source) if semantic else {}
            reads = [s for s in meter.statements if s.lstrip().lower().startswith(("select", "with"))]
            meter.reset()
            validation.validate_data(candidates.model, only={child["name"]})
            checks_sql = [s.lower() for s in meter.statements]
            bounded = all(" limit " in s or " top " in s for s in checks_sql)
            detail = {"mode": mode, "issues": issues, "home": (semantic or {}).get("dataset"), "looked_up": looked_up,
                      "lowering_statements": lowering, "validation_reads": len(reads),
                      "equivalence": report.get("equivalence"), "check_statements": len(checks_sql), "bounded": bounded}
            return (mode == "fully_modeled" and semantic["dataset"] == child["name"] and len(looked_up) == 1
                    and lowering == 0 and len(reads) == 2 and report["equivalence"] == "passed"
                    and 0 < len(checks_sql) <= 20 and bounded), detail

        @check("D-14 studio contracts")
        def _():
            # The contracts a query over the widest dataset proposes are sent within their limit, every key kept,
            # with the fields the query reads and the key whole.
            from ihub_semantic import refs
            from ihub_semantic.studio import inference
            from ihub_semantic.studio.modeling import Candidates, lower
            wide = max(model.datasets(), key=lambda d: len(d["fields"]))
            table = source.table(wide["source"])
            columns = [c["name"] for c in table["columns"][-3:]]
            sql = f"SELECT {', '.join(columns)} FROM \"{table['name']}\""
            metadata = source.metadata({table["name"]})
            analysis = inspect_query(sql, "sqlite", source, metadata)
            candidates = Candidates(model.copy(), wide["domain"])
            lower(candidates, analysis, sql, "Which rows?", metadata)
            targets = {r: refs.body_of(candidates.model, r) for r in sorted(candidates.used)}
            sent = inference.prompt_contracts(targets, analysis)
            reply = ChatResponse(Message.from_text("assistant", '{"observations": []}'))
            fake = FakeChatModel([reply])
            with ai.use(ai.Services(chat=fake)):
                infer({"questions": ["Which rows?"], "sql": sql}, analysis, metadata,
                      {"infer": True, "scope": None, "documentation": ""}, [], [], targets)
            payload = len(fake.requests[0].messages[1].text.encode()) if fake.requests else 0
            ref = f"dataset:{wide['name']}"
            told = {f["name"] for f in sent.get(ref, {}).get("fields", [])}
            whole, size = len(json.dumps(targets)), len(json.dumps(sent, ensure_ascii=False))
            detail = {"contracts": len(targets), "whole_bytes": whole, "sent_bytes": size, "payload_bytes": payload,
                      "fields": len(wide["fields"]), "fields_whole": len(told)}
            reads = {f["name"] for f in wide["fields"] if (f.get("expression") or {}).get("sql") in columns}
            return (ref in targets and whole > inference.CONTRACT_BYTES >= size and list(sent) == list(targets)
                    and set(wide["primary_key"]) | reads <= told and len(reads) == 3 and len(told) < 20
                    and 0 < payload <= 48 * 1024), detail

        @check("B-10 search")
        def _():
            # A source that has read nothing yet, on either vendor.
            fresh = (SQLiteSource(source.path, "local", cache_dir=config.DATA_DIR / "fresh")
                     if isinstance(source, SQLiteSource)
                     else type(source)(config.PROFILE, config.SOURCE_SCHEMA, cache_dir=config.DATA_DIR / "fresh"))
            saved = db.active_source
            db.active_source = lambda: fresh
            try:
                found = retrieval.search(model, "party", domain=sf.DOMAIN)
            finally:
                db.active_source = saved
            return bool(found["hits"]), {"warnings": found["warnings"]}

        @check("D-2 search key", limit=0)
        def _():
            # A search names what it reads without reading the tables: the model's content is serialized once
            # and the schema is named by its snapshot revision. Nothing is built again for the same content.
            import marshal
            from ihub_semantic import indexing
            schema = db.source_schema()
            now = store.published_model()  # earlier checks published; the second search reads another copy of it
            model_bytes, tables_bytes = len(marshal.dumps(now.elements, 2)), len(json.dumps(list(schema)))
            retrieval.search(now, "party", domain=sf.DOMAIN, dense=False)
            counted = {"serialized": 0, "cards": 0}
            real = {"json": json.dumps, "marshal": marshal.dumps, "table": cards.table_cards, "card": cards.card}

            def counting(dump):
                def dumps(*args, **kwargs):
                    out = dump(*args, **kwargs)
                    counted["serialized"] += len(out)
                    return out
                return dumps

            def carding(build):
                def card(*args, **kwargs):
                    counted["cards"] += 1
                    return build(*args, **kwargs)
                return card

            json.dumps, marshal.dumps = counting(real["json"]), counting(real["marshal"])
            cards.table_cards, cards.card = carding(real["table"]), carding(real["card"])
            try:
                found = retrieval.search(store.published_model(), "party", domain=sf.DOMAIN, dense=False)
                searched = dict(counted)
                counted["serialized"] = 0
                indexing.sources(schema)
                signed = counted["serialized"]
            finally:
                json.dumps, marshal.dumps = real["json"], real["marshal"]
                cards.table_cards, cards.card = real["table"], real["card"]
            detail = {"model_bytes": model_bytes, "tables_bytes": tables_bytes, "search": searched, "signature": signed,
                      "key": retrieval.tables_key(schema)[:40]}
            ok = (bool(found["hits"]) and searched["cards"] == 0 and signed < tables_bytes // 4
                  and searched["serialized"] <= model_bytes + 256 * 1024 < model_bytes + tables_bytes)
            return ok and retrieval.tables_key(schema).startswith("snapshot:"), detail

        @check("D-3 search work", limit=0)
        def _():
            # A search reads the postings of its own words and asks the vector store for the nearest texts: no
            # document is indexed again, the collection is never listed, and what the store is asked to return
            # is a few rank windows, not a share of the collection.
            import ihub_retrieval
            from ihub_core.testing import FakeEmbedder
            from ihub_semantic import indexing
            from ihub_vectorstore import InMemoryVectorStore
            asked, indexed = [], []

            class Counting(InMemoryVectorStore):
                def ids(self, name):
                    asked.append(("ids", self.count(name)))
                    return super().ids(name)

                def has(self, name, ids):
                    asked.append(("has", len(ids)))
                    return super().has(name, ids)

                def get(self, name, ids=None):
                    asked.append(("get", self.count(name) if ids is None else len(ids)))
                    return super().get(name, ids)

                def query(self, name, vector, k, where=None, ids=None):
                    asked.append(("query", k if ids is None else min(k, len(ids))))
                    return super().query(name, vector, k, where, ids)

            schema, now = db.source_schema(), store.published_model()
            documents = len(retrieval.documents(now, schema))
            real = ihub_retrieval.Corpus.__init__

            def counted(corpus, documents):
                real(corpus, documents)
                indexed.append(len(corpus))
            embedder = FakeEmbedder(lambda text: (1.0, 1.0 + len(text) % 7, 1.0 + len(text) % 5), max_batch_size=2048)
            with ai.use(ai.Services(embedder=embedder, store=Counting())):
                indexing.sync(schema)
                found = {}
                for domain in (None, sf.DOMAIN):
                    retrieval.search(now, "party", domain=domain)  # the first search of a scope asks about its texts
                    asked.clear()
                    ihub_retrieval.Corpus.__init__ = counted
                    try:
                        result = retrieval.search(store.published_model(), "party identifier", domain=domain, limit=30)
                    finally:
                        ihub_retrieval.Corpus.__init__ = real
                    found[domain or "all"] = {"mode": result["mode"], "hits": len(result["hits"]), "asked": list(asked)}
            worst = max(call[1] for f in found.values() for call in f["asked"])
            ok = all(f["mode"] == "hybrid" and f["hits"] == 30 and not any(call[0] == "ids" for call in f["asked"])
                     for f in found.values())
            return ok and not indexed and worst <= 16 * ihub_retrieval.RANK_WINDOW < documents, {
                "documents": documents, "indexed": sum(indexed), "worst": worst, **found}

        @check("D-12 snapshot memory", limit=None)
        def _():
            # The schema is in memory once, as the JSON it is saved as. After the paths that walk it (search,
            # the technical page, foreign keys, the status counts) no parsed table is left behind: the only
            # parsed tables alive are this process's own copy from `discover`. (Tables are counted, not columns:
            # the collector does not track a dict of plain values.)
            import gc
            retrieval.search(store.published_model(), "party identifier", dense=False)
            page = technical.table_page(model, sf.DOMAIN, query="id", limit=50)
            keys_found = len(source.foreign_keys({sf.HUB}))
            status = source.discovery_status()
            gc.collect()
            shape = {"name", "columns", "foreign_keys"}
            alive = sum(1 for o in gc.get_objects() if type(o) is dict and len(o) <= 6 and shape <= o.keys())
            saved = source.saved()
            raw = sum(len(e.body) + len(e.extra) for e in saved.all())
            detail = {"parsed_tables_alive": alive, "own_copy": len(tables), "raw_bytes": raw,
                      "page": len(page["tables"]), "keys": keys_found, "columns": status["columns"]}
            return (len(tables) <= alive <= len(tables) + 50 and page["tables"] and keys_found
                    and status["columns"] == sum(len(t["columns"]) for t in tables)), detail

        @check("D-13 profile and key check", limit=20)
        def _():
            ds = model.dataset(child["name"])
            profiled = technical.profile(ds["fields"][0]["name"], dataset=ds)
            checked = technical.key_check(ds, ds["primary_key"] or [ds["fields"][0]["name"]])
            sql = [s.lower() for s in meter.statements]
            bounded = all(" limit " in s or " top " in s for s in sql)
            return bool(sql) and bounded and "truncated" in profiled and "truncated" in checked, {
                "statements": len(sql), "bounded": bounded}

        @check("D-1 routing candidates", limit=None)
        def _():
            # A question ranks a bounded number of cards and keeps a bounded number of datasets, in the answer
            # and in the trace, with the chosen one among them and the number in scope beside them.
            from ihub_semantic import tracing
            asked = []
            real = routing.search
            routing.search = lambda *args, **kwargs: asked.append(kwargs["limit"]) or real(*args, **kwargs)
            try:
                with tracing.collect() as trace:
                    ranked = routing.rank_datasets("list parties", model, sf.DOMAIN, dense=False)
                    nothing = routing.rank_datasets("zzzz qqqq", model, sf.DOMAIN, dense=False)
            finally:
                routing.search = real
            traced = [len(r["candidates"]) for r in trace.retrieval]
            detail = {"candidates": len(ranked["candidates"]), "total": ranked["total"], "asked": asked,
                      "traced": traced, "fallback": len(nothing["candidates"])}
            return (len(ranked["candidates"]) <= routing.CANDIDATES == 50 < ranked["total"] and max(traced) <= 50
                    and max(asked) <= routing.ROUTING_HITS and sum(c["chosen"] for c in ranked["candidates"]) == 1
                    and nothing["fallback"] and sum(c["chosen"] for c in nothing["candidates"]) == 1), detail

        @check("D-5 table card", limit=None)
        def _():
            # The widest table's card is told in parts the embedding provider reads whole, and every column is
            # in one of them. A search answers with the table once, whichever part matched.
            from ihub_retrieval import MAX_EMBED_CHARS
            parts = cards.table_cards(widest)
            told = "\n".join(parts)
            last = widest["columns"][-1]["name"]
            found = retrieval.search(store.published_model(), f"{widest['name']} {last}", kinds=["technical"],
                                     dense=False, limit=30)
            refs_found = [h["ref"] for h in found["hits"]]
            holding = next(n for n, part in enumerate(parts, 1) if f"{last} (" in part)
            detail = {"columns": len(widest["columns"]), "parts": len(parts), "longest": max(map(len, parts)),
                      "limit": MAX_EMBED_CHARS, "hits": len(refs_found), "first": found["hits"][0]["summary"][:60]}
            return (len(parts) > 1 and all(len(p) <= MAX_EMBED_CHARS for p in parts)
                    and all(c["name"] in told for c in widest["columns"])
                    and len(set(refs_found)) == len(refs_found) and refs_found[0] == f"technical:{widest['name']}"
                    and f"(part {holding} of {len(parts)})" in found["hits"][0]["summary"]), detail

        @check("D-6 planner context", limit=None)
        def _():
            # The context fits its budget without a cut line, says what each list left out, and keeps the key and
            # the fields the question names of a dataset too wide to describe whole.
            budget = cards.PLANNER_CONTEXT_TOKENS * 4
            ranked = [d["name"] for d in model.datasets(sf.DOMAIN)]
            text, full = cards.planner_context(model, sf.DOMAIN, ranked, "2026-12-09")
            starts = ("Today is", "Bare identifiers", "Instructions:", "DATASET ", "  ", "OTHER DATASETS: ",
                      "RELATIONSHIP ", "METRIC ", "(")
            lines = text.split("\n")
            wide = max(model.datasets(), key=lambda d: len(d["fields"]))
            asked = wide["fields"][-1]
            first = [wide["name"]] + [n for n in ranked if n != wide["name"]]
            narrow, described = cards.planner_context(model, wide["domain"], first, "2026-12-09",
                                                      question=f"total {asked['label']} by day")
            tight, _ = cards.planner_context(model, wide["domain"], first, "2026-12-09", max_tokens=1500,
                                             question=f"total {asked['label']} by day")
            detail = {"chars": len(text), "full": len(full), "omitted": text.count("omitted"),
                      "wide_fields": len(wide["fields"]), "wide_chars": len(narrow), "wide_omitted": narrow.count("omitted"),
                      "tight_chars": len(tight), "tight_lines": tight.count("\n") + 1}
            return (len(text) <= budget and all(line.startswith(starts) for line in lines) and "omitted" in text
                    and f"DATASET {ranked[0]} " in text and "OTHER DATASETS: " in text and text.rstrip().endswith(")")
                    and len(narrow) <= budget and described[0] == wide["name"] and "omitted" in narrow
                    and all(f"  field {k} (" in each for each in (narrow, tight)
                            for k in [asked["name"], *wide["primary_key"]])
                    and len(tight) <= 6000 and "more fields omitted)" in tight
                    and all(line.startswith(starts) for line in tight.split("\n"))), detail

        @check("D-15 conversation history", limit=None)
        def _():
            # A follow-up in a conversation at its longest, whose plans read the widest dataset: the store is read
            # for a fixed number of turns, what is shown stays within the history budget with no plan cut part way,
            # and the request is still one the model planner takes.
            from ihub_semantic import accounting, conversation, conversation_store, planner
            kept = conversation_store.current()
            wide = max(model.datasets(), key=lambda d: len(d["fields"]))
            plan = {"type": "rows", "dataset": wide["name"], "columns": [f["name"] for f in wide["fields"]]}
            for n in range(conversation_store.TURNS_KEPT + 20):
                place = kept.begin("j.doe", "answering", "scale", str(n), question=f"Everything about {wide['label']} {n}",
                                   domain=wide["domain"])
                kept.finish("j.doe", "answering", "scale", str(n), place.attempt, status="ok", plan=plan, outcome="ok", row_count=n)
            budget = conversation.policy("answering")
            reads = []
            earlier = kept.earlier
            kept.earlier = lambda *a, **k: reads.append(k["limit"]) or earlier(*a, **k)
            try:
                thread = conversation.open("answering", "scale", "next", {"name": "j.doe"}, question="now only the first ten",
                                           domain=wide["domain"], same_domain=True)
            finally:
                del kept.earlier
            fake = FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps({"type": "rows", "dataset": wide["name"]})))])
            with ai.use(ai.Services(chat=fake)), accounting.run("planner") as account:
                planned = planner.plan_question("now only the first ten", model, wide["domain"], prefer_llm=True, history=thread)
                capacity = account.limits.capacity(account.profile, tools=False)
                sent = account.estimate(fake.requests[0]).tokens
            asked = fake.requests[0].messages[-1].text
            block = asked[asked.index("Conversation so far"):asked.index("Question: now only")]
            plans = [line.removeprefix("Plan: ") for line in block.split("\n") if line.startswith("Plan: ")]
            shown = planned["conversation"]
            detail = {"stored": thread.total, "read": reads, "shown": shown, "block_chars": len(block), "whole_plans": len(plans),
                      "request_tokens": sent, "capacity": capacity, "wide_fields": len(wide["fields"])}
            return (reads == [budget.turns + conversation.EXCERPTS] and len(thread.earlier) == reads[0]
                    # The conversation keeps its latest turns, the one being asked among them.
                    and thread.total == conversation_store.TURNS_KEPT - 1 and planned["planner"] == "llm"
                    and 0 < shown["sent"] <= reads[0] and shown["tokens"] <= budget.tokens
                    and shown["omitted"] == thread.total - shown["sent"] and "earlier turns are not shown" in block
                    and all(json.loads(text)["dataset"] == wide["name"] for text in plans)
                    and (plans or f"Plan (in brief): rows of {wide['name']}" in block)
                    and planned["llm"]["datasets"][0] == wide["name"] and sent <= capacity), detail

        @check("D-24 answer summary", limit=None)
        def _():
            # An answer of the widest dataset at the most rows an answer returns, summarized by a model that
            # spends every query it has on as much as one returns. The summary sends the source one statement,
            # frames a bounded number of cells, and sends the model a prompt and query outputs that do not grow
            # with the answer. A stream carries the rows once.
            import dataclasses
            from ihub_semantic import accounting, frames, insight
            from ihub_semantic.runtime import ask_query

            def said(text, calls=()):
                return ChatResponse(Message("assistant", (TextPart(text),), tuple(calls)))

            def writer():
                asked = [{"columns": names[:40], "limit": 50}, {"group_by": [names[1]], "limit": 50},
                         {"columns": names, "limit": 50}, {"group_by": names[:6], "share": True, "limit": 50},
                         {"columns": names[:12], "distinct": True, "limit": 50}, {"measures": [{"fn": "count"}]},
                         {"measures": [{"fn": "count"}]}]
                calls = [ToolCall(f"q{n}", "query_result", json.dumps(q)) for n, q in enumerate(asked)]
                return FakeChatModel([said("", calls[:3]), said("", calls[3:5]), said("", calls[5:]),
                                      said(json.dumps({"summary": "Written.", "follow_ups": ["What else?"]}))])

            listed = ask_query({"type": "rows", "dataset": child["name"], "limit": 100}, model)
            meter.reset()
            names = [c["key"] for c in listed["columns"]]
            fake = writer()
            with ai.use(dataclasses.replace(ai.current(), chat=fake)):
                behind = insight.summarize("List them", listed, model, child["domain"])
            counted = len(meter.statements)

            wide = max(model.datasets(), key=lambda d: len(d["fields"]))
            names = [f["name"] for f in wide["fields"]]
            few = [[f"{name} {r}" if n % 3 else r * n for n, name in enumerate(names)] for r in range(500)]
            answer = {**listed, "query": {"type": "rows", "dataset": wide["name"], "limit": 50_000},
                      "columns": [{"key": f["name"], "label": f["label"]} for f in wide["fields"]],
                      "rows": [few[r % 500] for r in range(50_000)], "row_count": 50_000,
                      "steps": [{"text": f"Read {wide['label']}", "element": f"dataset:{wide['name']}"}]}
            meter.reset()
            fake = writer()
            began = time.perf_counter()
            with ai.use(dataclasses.replace(ai.current(), chat=fake)), accounting.run("answering") as account:
                summary = insight.summarize("Everything about " + wide["label"], answer, model, wide["domain"])
                capacity = account.limits.capacity(account.profile, tools=True)
                sent = account.estimate(fake.requests[-1]).tokens
                most = account.limits.tool_result_bytes
            seconds = round(time.perf_counter() - began, 2)
            wide_sent = len(meter.statements)
            outputs = [len(m.text.encode()) for m in fake.requests[-1].messages if m.role == "tool"]
            prompt = len(fake.requests[0].messages[-1].text)
            framed = frames.MAX_CELLS // len(names) if len(names) * 50_000 > frames.MAX_CELLS else None

            plan = FakeChatModel([said(json.dumps({"type": "rows", "dataset": child["name"], "limit": 5000})),
                                  said(json.dumps({"summary": "Written."}))])
            with ai.use(dataclasses.replace(ai.current(), chat=plan)):
                stream = TestClient(app).post("/api/ask", headers={"Accept": "text/event-stream"}, json={
                    "domain": child["domain"], "question": f"List {child['label']}", "summary": True})
            events = {}
            for block in stream.text.split("\n\n"):
                kind = next((line[7:] for line in block.split("\n") if line.startswith("event: ")), None)
                if kind in ("partial", "result"):
                    events.setdefault(kind, []).append(block)
            partial, result = (json.loads("".join(line[6:] for line in events.get(kind, [""])[0].split("\n")
                                                  if line.startswith("data: ")) or "{}") for kind in ("partial", "result"))
            detail = {"count_statements": counted, "behind": behind.get("basis"), "wide_fields": len(names),
                      "wide_statements": wide_sent, "status": summary["status"], "basis": summary.get("basis"),
                      "queries": summary.get("queries"), "prompt_chars": prompt, "output_bytes": outputs, "most": most,
                      "request_tokens": sent, "capacity": capacity, "seconds": seconds,
                      "stream": {k: len(v[0]) for k, v in events.items()}, "stream_rows": len(partial.get("rows") or [])}
            return (counted == 1 and behind.get("basis") == {"rows": 100, "complete": False, "total_rows": sf.CHILD_ROWS}
                    and summary["status"] == "ok" and summary["queries"] == insight.QUERIES
                    and wide_sent <= 1 and summary["basis"].get("profiled_rows") == framed
                    and prompt <= insight.PROFILE_CHARS + insight.CATALOG_TOKENS * 4 + 4000
                    and len(outputs) == insight.QUERIES + 1 and max(outputs) <= most and sent <= capacity
                    and len(events.get("partial", [])) == len(events.get("result", [])) == 1
                    and len(partial["rows"]) == 5000 and "rows" not in result and result["summary"]["status"] == "ok"
                    and len(events["result"][0]) <= 64 * 1024), detail

        @check("D-7 catalog indexes", limit=None)
        def _():
            queries = {"decisions": "SELECT * FROM decisions WHERE element = ?",
                       "proposals": "SELECT * FROM proposals WHERE change_set_id = ?",
                       "history": "SELECT * FROM element_history WHERE kind = ? AND id = ?"}
            if db.catalog_database().dialect != "sqlite":
                return True, {"skipped": "reads SQLite query plans"}
            with db.catalog_conn() as c:
                plans = {k: " ".join(str(r[-1]) for r in c.execute(f"EXPLAIN QUERY PLAN {q}", ("x",) * q.count("?")))
                         for k, q in queries.items()}
            scans = [k for k, p in plans.items() if p.startswith("SCAN")]
            return not scans, {"scans": scans}

        @check("D-20 store statements", limit=None)
        def _():
            # On PostgreSQL or Azure SQL each statement to the catalog's store is a round trip. A request sends
            # a fixed few, whatever the catalog holds, and a server store sends no more than SQLite does here.
            sent = []

            def count(*_):
                sent.append(1)
            engine = db.catalog_database().engine
            sa.event.listen(engine, "before_cursor_execute", count)

            def statements(call):
                del sent[:]
                assert call().status_code == 200
                return len(sent)
            try:
                draft = store.create_change_set("Scale statements", "j.doe")["id"]
                asked = {"domain": sf.DOMAIN, "question": f"How many {plain['label']} are there?"}
                found = {
                    "index": statements(lambda: client.get("/api/model")),
                    "dataset": statements(lambda: client.get(f"/api/model/dataset/{plain['name']}")),
                    "search": statements(lambda: client.get("/api/model/search", params={"q": "party"})),
                    "ask": statements(lambda: client.post("/api/ask", headers=editor, json=asked)),
                    "edit": statements(lambda: client.post("/api/edit", headers=editor, json={
                        "cs_id": draft, "kind": "dataset", "element_id": plain["name"],
                        "after": {**plain, "description": "Counted"}})),
                    "changesets": statements(lambda: client.get("/api/changesets")),
                }
                proposal = store.list_proposals(draft)[0]["id"]
                found["decide"] = statements(lambda: client.post(f"/api/proposals/{proposal}/decide", headers=reviewer,
                                                                 json={"decision": "accept"}))
                store.abandon_change_set(draft, "j.doe", "developer")
            finally:
                sa.event.remove(engine, "before_cursor_execute", count)
            limits = {"index": 4, "dataset": 4, "search": 4, "ask": 4, "edit": 12, "changesets": 4, "decide": 12}
            return all(found[name] <= limit for name, limit in limits.items()), found

        @check("D-21 word index", limit=0)
        def _():
            # The store's word index holds each text once. A pass over an unchanged catalog writes nothing and
            # never lists it. A search asks it a fixed few things (which of the question's words texts hold,
            # each word's best texts, words spelt like an unknown one) and is handed a bounded number of
            # texts, whatever the catalog holds. An edit writes the texts it changed.
            import dataclasses
            import ihub_retrieval
            from ihub_semantic import indexing
            from ihub_semantic.storage import fulltext
            index, calls = fulltext.current(), []

            class Counting:
                def __getattr__(self, name):
                    found = getattr(index, name)
                    if name not in ("has", "add", "delete", "ids", "count", "statistics", "candidates", "unsettled", "near"):
                        return found

                    def call(*args, **kwargs):
                        out = found(*args, **kwargs)
                        calls.append((name, len(args[0]) if name in ("add", "delete", "has") else
                                      max(map(len, out), default=0) if name == "candidates" else
                                      len(out) if name in ("ids", "unsettled") else 0))
                        return out
                    return call

            def window():
                seen = list(calls)
                del calls[:]
                return seen
            schema = db.source_schema()
            texts = len({doc.word_key for _, _, build in indexing.sources(schema) for doc in build()})
            with ai.use(dataclasses.replace(ai.current(), words=Counting())):
                indexing.sync(schema)  # writes what is missing and prunes what earlier checks left
                settle = getattr(index, "settle", None)
                if settle is not None:  # SQL Server reads what was written in the background
                    settle(600.0)
                window()
                again = indexing.sync(schema)["words"]
                unchanged = window()
                retrieval.search(store.published_model(), "party", dense=False)
                window()
                found = {}
                for question in ("party identifier", "id", "acount identifer"):
                    result = retrieval.search(store.published_model(), question, dense=False, limit=30)
                    found[question] = {"hits": len(result["hits"]), "asked": window()}
                draft = store.create_change_set("Scale words", "j.doe")["id"]
                assert client.post("/api/edit", headers=editor, json={
                    "cs_id": draft, "kind": "dataset", "element_id": plain["name"],
                    "after": {**plain, "description": "The quokka register"}}).status_code == 200
                window()
                edited = retrieval.search(store.get_model(draft), "quokka register", dense=False, limit=5)
                wrote = window()
                store.abandon_change_set(draft, "j.doe", "developer")
            asked = [call for f in found.values() for call in f["asked"]]
            added = sum(size for name, size in wrote if name == "add")
            detail = {"texts": texts, "stored": index.count(), "unchanged": unchanged, "again": again, **found,
                      "edit_added": added, "edit_first": edited["hits"][0]["ref"] if edited["hits"] else None}
            return (index.count() >= texts > 5_000 and again["written"] == 0 and again["pruned"] == 0
                    and not any(name in ("ids", "add", "delete", "has") for name, _ in unchanged + asked)
                    and all(f["hits"] and len(f["asked"]) <= 6 for f in found.values())
                    and all(sum(name == "candidates" for name, _ in f["asked"]) == 1 for f in found.values())
                    and max(size for name, size in asked if name == "candidates") <= 16 * ihub_retrieval.WORD_CANDIDATES < texts
                    and any(name == "near" for name, _ in found["acount identifer"]["asked"])
                    and 0 < added <= 2 * (len(plain["fields"]) + 1)
                    and edited["hits"] and edited["hits"][0]["ref"] == f"dataset:{plain['name']}"), detail

        @check("D-22 words in memory", limit=0)
        def _():
            # A server answers searches by words from a copy of the store's index in its own memory. Filling
            # the copy is one statement for each `LOAD_ROWS` texts and a fixed few more, a search then asks
            # the store nothing, and the copy takes a few kilobytes a text, within what it may.
            import dataclasses
            from ihub_semantic.storage import fulltext
            served = fulltext.current()
            if not isinstance(served, fulltext.Mirror):
                return False, {"index": type(served).__name__}
            kept, calls = served.kept, []

            class Counting:
                def __getattr__(self, name):
                    found = getattr(kept, name)
                    if not callable(found):
                        return found

                    def call(*args, **kwargs):
                        calls.append(name)
                        return found(*args, **kwargs)
                    return call
            copy = fulltext.Mirror(Counting(), served.megabytes)
            began = time.perf_counter()
            filled = copy.load()
            took, filling = time.perf_counter() - began, list(calls)
            found = {}
            with ai.use(dataclasses.replace(ai.current(), words=copy)):
                retrieval.search(store.published_model(), "party", dense=False)  # learns what the copy holds
                del calls[:]
                for question in ("party identifier", "id", "acount identifer"):
                    found[question] = len(retrieval.search(store.published_model(), question, dense=False, limit=30)["hits"])
            said, texts = copy.status(), kept.count()
            pages = filling.count("rows")
            detail = {"texts": texts, "fill_seconds": round(took, 2), "fill_calls": len(filling), "pages": pages,
                      "search_calls": list(calls), "hits": found, **said}
            return (filled and said["served_from"] == "memory" and said["texts"] == texts > 5_000
                    and pages <= texts // fulltext.LOAD_ROWS + 1 and len(filling) <= pages + 4
                    and [name for name in calls if name != "state"] == [] and calls.count("state") <= 1
                    and all(found.values()) and said["megabytes"] <= min(served.megabytes, 2 + texts * 0.003)), detail

        @check("D-8 model reads", limit=None)
        def _():
            draft = store.create_change_set("Scale bulk", "j.doe")["id"]
            store.get_model(draft)
            parsed, real = [], json.loads
            json.loads = lambda *a, **k: parsed.append(1) or real(*a, **k)
            try:
                for _ in range(5):
                    store.published_model(), store.get_model(draft)
                reads = len(parsed)
                with db.catalog_transaction():
                    for ds in model.datasets(sf.DOMAIN)[:50]:
                        store.add_proposal(draft, "dataset", ds["name"], after={**ds, "label": ds["label"] + " (bulk)"},
                                           author="j.doe")
                    store.get_model(draft)
            finally:
                json.loads = real
            store.abandon_change_set(draft, "j.doe", "developer")
            # Repeat reads parse nothing, and 50 proposals parse a few values each, not the change set each time.
            return reads == 0 and len(parsed) - reads <= 50 * 12, {"reads": reads, "bulk": len(parsed) - reads}

        @check("D-9 list pages", limit=None)
        def _():
            # Lists that grow with use: 450 of each, read through the API a page at a time.
            name = model.datasets(sf.DOMAIN)[0]["name"]
            with db.catalog_transaction():
                # Every question carries a brief and more linked proposals than a page shows of them.
                linked = store.create_change_set("Scale linked", "j.doe")["id"]
                drafted = [store.add_proposal(linked, "dataset", ds["name"], after={**ds, "label": ds["label"] + " (asked)"},
                                              author="j.doe")["id"] for ds in model.datasets(sf.DOMAIN)[:30]]
                for n in range(450):
                    store.create_change_set(f"Scale {n}", "j.doe")
                    store.add_decision(f"dataset:{name}", "note", f"Decision {n}")
                    asked = store.create_question(f"dataset:{name}", "j.doe", "business_owner", f"Question {n}",
                                                  background="Why this is asked. " * 20, evidence=["A fact"] * 5)
                    store.link_question(asked["id"], drafted, "RUN-scale")
                    store.create_correction("j.doe", f"Report {n}", {"steps": [{"text": "Read"}], "rows": [[0]] * 500},
                                            0, f"dataset:{name}", "wrong_result", "saw", "expected")
            paths = {"/api/changesets": {}, "/api/decisions": {"element": f"dataset:{name}"},
                     "/api/questions": {"status": "open"}, "/api/corrections": {"open": True}}
            found = {}
            for path, params in paths.items():
                first = client.get(path, params=params).json()
                last = client.get(path, params={**params, "limit": store.PAGE_MAX, "cursor": first["next"]})
                found[path] = {"items": len(first["items"]), "total": first["total"], "next": bool(first["next"]),
                               "bytes": len(last.content), "then": len(last.json()["items"])}
            history = client.get(f"/api/history/dataset/{name}").json()
            refused = client.get("/api/decisions", params={"limit": store.PAGE_MAX + 1}).status_code
            asked = client.get("/api/questions", params={"status": "open", "limit": 1}).json()["items"][0]
            found["/api/questions"]["linked"] = [len(asked["proposal_ids"]), asked["proposal_total"]]
            # A card reads its question's proposals by ID: the first of them, without the dataset bodies.
            card = client.get(f"/api/questions/{asked['id']}/proposals")
            shown = {"items": len(card.json()["items"]), "total": card.json()["total"], "bytes": len(card.content)}
            store.abandon_change_set(linked, "j.doe", "developer")
            ok = found["/api/questions"]["linked"] == [store.LINKED_PROPOSALS, 30] and shown["items"] == store.LINKED_PROPOSALS \
                and shown["total"] == 30 and shown["bytes"] <= 64 * 1024 and all(f["items"] == store.PAGE_SIZE and f["total"] >= 450 and f["next"] and f["then"] == store.PAGE_MAX
                     and f["bytes"] <= 512 * 1024 for f in found.values())
            return ok and refused == 422 and set(history) == {"items", "next", "total"}, {**found, "card": shown, "refused": refused}

        @check("D-9 model bytes", limit=0)
        def _():
            # The index carries no part that grows without bound per element; the widest dataset, a diagram's
            # cards and a search are each one bounded response.
            index = client.get("/api/model")
            listed = index.json()
            datasets = store.published_model().datasets()
            widest = max(datasets, key=lambda d: len(d["fields"]))
            whole = client.get(f"/api/model/dataset/{widest['name']}")
            cards = client.post("/api/model/cards", json={"datasets": [d["name"] for d in datasets[:200]]})
            too_many = client.post("/api/model/cards", json={"datasets": [d["name"] for d in datasets[:201]]})
            found = client.get("/api/model/search", params={"q": "id", "limit": 50})
            sizes = {"index": len(index.content), "widest": len(whole.content), "cards": len(cards.content),
                     "search": len(found.content), "datasets": len(datasets), "widest_fields": len(widest["fields"])}
            ok = (len(listed["elements"]["dataset"]) == len(datasets)
                  and not any("fields" in d for d in listed["elements"]["dataset"].values())
                  and not any("values" in v for v in listed["elements"]["value_mapping"].values())
                  and not any("/" in ref for ref in listed["certifications"])
                  and whole.json()["body"] == widest and len(cards.json()) == min(len(datasets), 200)
                  and all(len(c["fields"]) <= 12 for c in cards.json().values()) and too_many.status_code == 422
                  and len(found.json()["hits"]) == 50 and found.json()["more"] is True
                  and sizes["index"] <= 1024 * 1024 and sizes["widest"] <= 1024 * 1024
                  and sizes["cards"] <= 512 * 1024 and sizes["search"] <= 64 * 1024)
            return ok, sizes

        @check("D-11 validation issues", limit=IMPLICIT)
        def _():
            # A draft where 300 datasets read a table that is not there: an error for each, and more below them.
            broken = store.create_change_set("Scale broken sources", "j.doe")["id"]
            with db.catalog_transaction():
                for ds in store.get_model(broken).datasets(sf.DOMAIN)[:300]:
                    store.add_proposal(broken, "dataset", ds["name"], after={**ds, "source": "NO_SUCH_TABLE"},
                                       author="j.doe")
            first = client.get("/api/validate", params={"cs": broken})
            page, limit = first.json(), checking.ISSUES_PAGE
            after = client.get("/api/validate", params={"cs": broken, "offset": limit}).json()["issues"]
            review = client.get(f"/api/changesets/{broken}").json()
            store.abandon_change_set(broken, "j.doe", "developer")
            ok = (len(page["issues"]) == limit and page["issue_counts"]["error"] >= 300 and len(after) == limit
                  and page["issues"][0] != after[0] and len(review["validation"]) == limit
                  and review["validation_counts"]["error"] == page["issue_counts"]["error"])
            return ok and len(first.content) <= 256 * 1024, {"bytes": len(first.content), **page["issue_counts"]}

    print(json.dumps({"setup": setup, "results": results}))


# ---------------------------------------------------------------- pytest side

@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    path = sf.cached_sqlite(PROFILE)
    env = dict(os.environ, CATALOG_PROFILE="local", CATALOG_SOURCE="sqlite", CATALOG_SQLITE_PATH=str(path),
               CATALOG_DATA_DIR=str(tmp_path_factory.mktemp("scale-data")), CATALOG_STORE="sqlite")
    run = subprocess.run([sys.executable, __file__], cwd=PATHS.home, env=env, capture_output=True, text=True,
                         timeout=1800 if PROFILE == "reference" else 600)
    assert run.returncode == 0, run.stderr[-6000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_the_catalog_has_the_reference_size(outcome):
    setup = outcome["setup"]
    assert setup["datasets"] == sf.DATASETS and setup["tests"] == sf.TESTS
    assert setup["relationships"] == sf.RELATIONSHIPS
    assert setup["fields"] >= 0.9 * sf.FIELDS
    assert setup["tables"] == len(sf.layout(*sf.PROFILES[PROFILE])["tables"])


def test_every_check_is_listed(outcome):
    assert set(outcome["results"]) == set(CHECKS)


@pytest.mark.parametrize("check", [
    pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=f"{name.split()[0]}: {why}")) if why else name
    for name, why in CHECKS.items()])
def test_scale(outcome, check):
    result = outcome["results"][check]
    assert result["ok"], result


if __name__ == "__main__":
    main()
