"""Request paths stay bounded on a production-sized source and catalog (docs/scale.md).

The checks run in a fresh process on the generated `small` schema (1,200 tables), or the reference one when
IHUB_SCALE=reference, with a catalog of the reference size published on it. Those of starting a catalog from a
data dictionary (`IMPORTING`) run in a second process, where the catalog starts empty and the import brings it
to the reference size; the last of them then publishes 500 picked tables on top of it. They count work rather than time it:
statements sent to the source, reflection of the whole schema, items and bytes per response, prompt size and
whether a required prompt fits. Each result is keyed by the register ID it enforces. A known violation is a strict
expected failure, so fixing one fails the run until its marker is removed and the register updated.
"""

from __future__ import annotations

import json
import os
import re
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
    "D-26 assistant turn": None,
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
    "D-39 a person's conversations": None,
    "D-41 agent files": None,
    "D-42 an investigation": None,
    "D-43 a person's investigations": None,
    "D-24 answer summary": None,
    "D-25 lookup join key": None,
    "D-27 lookup fields": None,
    "D-28 staging a finding": None,
    "D-29 reading again and staging together": None,
    "D-30 count grouped across a relationship": None,
    "D-31 a table of 1,000 columns": None,
    "D-31 dictionary import": None,
    "D-33 fill-in": None,
    "D-32 unreviewed marks": None,
    "D-34 publishing picked tables": None,
}
# The checks of starting a catalog from a data dictionary. They run in a process of their own, in this order:
# an import is measured into an empty catalog, which the catalog the other checks read is not.
IMPORTING = ("D-31 a table of 1,000 columns", "D-31 dictionary import", "D-33 fill-in", "D-32 unreviewed marks",
             "D-34 publishing picked tables")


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


def checker(meter: Meter, results: dict):
    """The decorator a check is written with. A check returns whether it holds and what it found; it fails as
    well when it sent the source more statements than `limit`, or had the whole schema reflected."""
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
    return check


def agent_files() -> dict[str, str]:
    """A repository at the limits of a sync (`ihub_assets.Limits`): 1,000 files for a coding assistant, about 6 MB of
    them, among 20,000 others."""
    def prose(path: str, characters: int) -> str:
        line = f"{path}: say which rule is documented and which nobody has written down.\n"
        return line * (characters // len(line))

    files = {name: prose(name, 2_000) for name in ("AGENTS.md", ".github/copilot-instructions.md")}
    files[".mcp.json"] = json.dumps({"mcpServers": {"catalog": {"type": "http", "url": "https://catalog.invalid/mcp"}}})
    for n in range(297):
        path = f".github/agents/steward-{n:03d}.agent.md"
        files[path] = (f"---\nname: Steward {n:03d}\ndescription: Explains what team {n} publishes.\n"
                       f'tools: ["catalog/get_metric", "catalog/get_lineage", "read"]\n---\n{prose(path, 4_000)}')
    for n in range(200):
        path = f".github/instructions/area-{n:03d}.instructions.md"
        files[path] = f'---\napplyTo: "area-{n:03d}/**/*.sql"\n---\n{prose(path, 2_000)}'
    for n in range(125):
        folder = f".github/skills/explain-{n:03d}"
        files[f"{folder}/SKILL.md"] = (f"---\nname: explain-{n:03d}\ndescription: Explains a definition, way {n}.\n---\n{prose(folder, 5_000)}"
                                       + "".join(f"Read [part {part}](references/{part}.md).\n" for part in "abc"))
        files |= {f"{folder}/references/{part}.md": prose(folder + part, 10_000) for part in "abc"}
    return files | {f"area-{n % 200:03d}/reports/query_{n:05d}.sql": "SELECT 1" for n in range(20_000)}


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

    check = checker(meter, results)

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

        @check("D-26 assistant turn", limit=None)
        def _():
            # A turn's context grows neither with the tables its query names nor with its change set.
            user = {"name": "j.doe", "role": "developer"}
            datasets = model.datasets(sf.DOMAIN)
            wide = max(datasets, key=lambda d: len(d["fields"]))
            read = [wide] + [d for d in datasets if d["name"] != wide["name"]][:14]
            tables = [d["source"].split(".")[-1] for d in read] + [referring, "NO_SUCH_TABLE"]
            sql = "SELECT * FROM " + " JOIN ".join(
                f'"{t}" t{n}' + (" ON 1 = 1" if n else "") for n, t in enumerate(tables))
            before = len(meter.statements)
            named = assistant.build_context(None, None, model, user, messages=[
                {"role": "user", "content": "Model this join\n" + sql}])
            asked_source = len(meter.statements) - before
            titles = [t for t in named["sections"] if t.startswith("Named in your SQL dataset:")]
            shortened = {p["title"]: p.get("rendering") for p in named["parts"]}
            ok = (not named["budget"]["blocked"] and len(named["query"]["tables"]) == 17 and len(titles) == 12
                  and titles[0] == f"Named in your SQL dataset:{wide['name']}" and shortened[titles[0]] is not None
                  and "Other tables in your SQL" in named["sections"] and asked_source == 0)
            # 500 proposals in the change set: three statements read them, and at most 21 bodies.
            cs = store.create_change_set("Scale proposals", "j.doe")["id"]
            with db.catalog_transaction():
                for n in range(5):
                    for ds in datasets[:100]:
                        store.add_proposal(cs, "dataset", ds["name"], after={**ds, "label": f"{ds['label']} ({n})"},
                                           author="j.doe")
            draft = store.get_model(cs)
            sent, loaded, load = [], [], store._load_proposal

            def count(conn, cursor, statement, *_):
                if re.search(r'\bFROM "?proposals"?\b', statement, re.I):
                    sent.append(statement)
            engine = db.catalog_database().engine
            sa.event.listen(engine, "before_cursor_execute", count)
            store._load_proposal = lambda row: loaded.append(1) or load(row)
            try:
                turn = assistant.build_context({"kind": "dataset", "id": datasets[0]["name"]}, cs, draft, user,
                                               messages=[{"role": "user", "content": "What is proposed here?"}])
                reads, bodies = len(sent), len(loaded)
                element = assistant.run_tool("get_element", {"ref": f"dataset:{datasets[0]['name']}"},
                                             assistant.Ctx(cs, user))
            finally:
                store._load_proposal = load
                sa.event.remove(engine, "before_cursor_execute", count)
                store.abandon_change_set(cs, "j.doe", "developer")
            told = [t for t in turn["sections"] if t.startswith("Active change set proposal")]
            counted = "Proposals of the change set not shown here" in turn["sections"]
            ok = ok and reads == 3 and bodies <= 21 and 5 <= len(told) <= 20 and counted \
                and len(element.get("proposals") or []) == 5 and not turn["budget"]["blocked"]
            return ok, {"named": len(titles), "of": len(named["query"]["tables"]), "rendering": shortened[titles[0]],
                        "source_statements": asked_source, "required": named["budget"]["required"],
                        "proposal_statements": reads, "bodies": bodies, "told": len(told), "counted": counted,
                        "element_proposals": len(element.get("proposals") or [])}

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

        @check("D-25 lookup join key", limit=None)
        def _():
            # A reviewed join keyed by two tables: the hub is matched on a field of the child and one of its parent.
            # Lowering tells it from the child, which gains a lookup field, without reading the source;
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
            looked_up = [f["name"] for f in candidates.model.dataset(child["name"])["fields"] if f.get("lookup")]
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

        @check("D-27 lookup fields", limit=20)
        def _():
            # Every dataset with a relationship that leads to one row gains lookup fields, up to three steps away.
            # Validation of that catalog follows them in the model alone, a query that names no lookup compiles to
            # the SQL it had, one that names a lookup joins its path and nothing else, and a profile and a key
            # check of a lookup field read a bounded prefix.
            from ihub_semantic import lookups
            from ihub_semantic.compiler import compile_query
            from ihub_semantic.models import normalize
            from ihub_semantic.semantic_query import RowsQuery
            trial, gained, added = model.copy(), {}, 0
            for ds in model.datasets():
                fields = list(ds["fields"])
                for path in lookups.reachable(model, ds["name"])[:6]:
                    read = model.dataset(path[-1].other)["fields"][0]["name"]
                    name, field = lookups.make(model, {**ds, "fields": fields}, [s.relationship["name"] for s in path], read)
                    if field:
                        fields.append(field)
                        gained.setdefault(ds["name"], []).append((name, len(path)))
                if len(fields) > len(ds["fields"]):
                    trial.put("dataset", ds["name"], normalize("dataset", {**ds, "fields": fields}))
                    added += len(fields) - len(ds["fields"])

            def errors(m):
                began = time.perf_counter()
                found = [i for i in validation.validate_structure(m) if i["level"] == "error"]
                return len(found), time.perf_counter() - began
            (was, before), (now, after) = errors(model), errors(trial)
            validated = len(meter.statements)
            home = max(gained, key=lambda name: max(steps for _, steps in gained[name]))
            deep, steps = max(gained[home], key=lambda g: g[1])
            plain = [f["name"] for f in model.dataset(home)["fields"]][:3]
            unchanged = compile_query(RowsQuery(dataset=home, columns=plain), model, "tsql")["sql"] == \
                compile_query(RowsQuery(dataset=home, columns=plain), trial, "tsql")["sql"]
            one = compile_query(RowsQuery(dataset=home, columns=[plain[0], deep]), trial, "tsql")["sql"]
            began = time.perf_counter()
            most = 0
            for name, names in gained.items():
                sql = compile_query(RowsQuery(dataset=name, columns=[n for n, _ in names]), trial, "tsql")["sql"]
                most = max(most, sql.upper().count("LEFT JOIN"))
            compiled = time.perf_counter() - began
            meter.reset()
            body = trial.dataset(home)
            profiled = technical.profile(deep, dataset=body, model=trial)
            checked = technical.key_check(body, [plain[0], deep], model=trial)
            sent = [s.lower() for s in meter.statements]
            bounded = all(" limit " in s or " top " in s for s in sent)
            detail = {"datasets": len(gained), "lookups": added, "errors": [was, now], "validate_statements": validated,
                      "validate_seconds": [round(before, 2), round(after, 2)], "unchanged": unchanged, "steps": steps,
                      "joins": one.upper().count("LEFT JOIN"), "most_joins": most, "compile_seconds": round(compiled, 2),
                      "statements": len(sent), "bounded": bounded}
            return (len(gained) >= 100 and now == was and validated == 0 and after <= before + 5 and unchanged
                    and steps == lookups.MAX_STEPS and one.upper().count("LEFT JOIN") == steps and most <= 18
                    and compiled <= 0.05 * len(gained) + 5 and bool(sent) and bounded
                    and "truncated" in profiled and "truncated" in checked), detail

        @check("D-28 staging a finding", limit=None)
        def _():
            # The assistant reads a reference query once for each state of the draft, and each reading measures
            # the query's joins on the source. The same query asked again, a wrong number and the check that a
            # finding is still what was read send the source nothing; staging reads once more, for what remains.
            sql = (f'SELECT c.CHILD_ID, p.CODE FROM "{sf.PARENT}" p JOIN "{sf.CHILD}" c ON p.PARENT_ID = c.PARENT_ID '
                   f'JOIN "{sf.HUB}" h ON c.STATUS = h.PARTY_TYPE')
            source.saved().clear_results()  # no measurement kept by an earlier check (D-29)
            ctx = assistant.Ctx(None, {"name": "j.doe", "role": "developer"})
            ctx.domain = child["domain"]
            asked = {"sql": sql, "dialect": "sqlite"}
            parsed = assistant.run_tool("parse_reference_query", asked, ctx)
            reading = len(meter.statements)
            again = assistant.run_tool("parse_reference_query", {**asked, "title": "Save this query"}, ctx)
            refused = assistant.run_tool("apply_extraction_option", {"finding_id": 10_000, "option_index": 0}, ctx)
            repeated = len(meter.statements) - reading
            staged = assistant.run_tool("apply_extraction_option", {
                "finding_id": again["findings"][0]["id"], "option_index": 0}, ctx)
            staging = len(meter.statements) - reading - repeated
            if staged.get("change_set_id"):
                store.abandon_change_set(staged["change_set_id"], "j.doe", "developer")
            detail = {"findings": len(parsed.get("findings") or []), "reading_statements": reading,
                      "repeated_statements": repeated, "staging_statements": staging,
                      "refused": (refused.get("error") or "")[:60], "proposals": len(staged.get("proposals") or []),
                      "error": parsed.get("error") or staged.get("error")}
            return (reading > 0 and repeated == 0 and "There is no finding 10000" in (refused.get("error") or "")
                    and len(staged.get("proposals") or []) == 1 and staging <= reading), detail

        @check("D-29 reading again and staging together", limit=None)
        def _():
            # A query is read again whenever its draft changes, and each reading measured every join. What the
            # source answered is kept, so a second reading and the reading after a staging send it nothing; a
            # write to another change set leaves a draft's revision, so it costs a staging no reading; and the
            # SQL page stages its choices in one request, onto the draft they were read from.
            from ihub_semantic import refs
            sql = (f'SELECT c.CHILD_ID, p.CODE FROM "{sf.PARENT}" p JOIN "{sf.CHILD}" c ON p.PARENT_ID = c.PARENT_ID '
                   f'JOIN "{sf.HUB}" h ON c.STATUS = h.PARTY_TYPE')
            source.saved().clear_results()
            body = {"sql": sql, "dialect": "sqlite", "domain": child["domain"]}
            first = client.post("/api/extract", json=body, headers=editor).json()
            reading = len(meter.statements)
            again = client.post("/api/extract", json=body, headers=editor).json()
            reread = len(meter.statements) - reading
            same = [f["id"] for f in again["findings"]] == [f["id"] for f in first["findings"]]
            began = time.perf_counter()
            refs.digest(store.published_model().elements)
            digest_ms = round((time.perf_counter() - began) * 1000, 1)

            mine, other = (store.create_change_set(title, "j.doe")["id"] for title in ("Mine", "Someone else's work"))
            store.add_proposal(mine, "dataset", plain["name"], after={**plain, "description": "Edited here"},
                               author="j.doe")
            ctx = assistant.Ctx(mine, {"name": "j.doe", "role": "developer"})
            ctx.domain = child["domain"]
            parsed = assistant.run_tool("parse_reference_query", {"sql": sql, "dialect": "sqlite"}, ctx)
            save = next(f["id"] for f in parsed["findings"] if f["title"] == "Save this query")
            read_at = ctx.reading.revision
            store.add_proposal(other, "dataset", hub["name"], after={**hub, "description": "Edited meanwhile"},
                               author="a.lee")
            began = time.perf_counter()  # the draft is built again from the store, and found to hold what it held
            unchanged = store.draft_revision(mine) == read_at != first["draft_revision"]
            revision_ms = round((time.perf_counter() - began) * 1000, 1)
            readings, read, sent = [], assistant.extract, len(meter.statements)
            assistant.extract = lambda *args, **kwargs: readings.append(1) or read(*args, **kwargs)
            try:
                staged = assistant.run_tool("apply_extraction_option", {"finding_id": save, "option_index": 0}, ctx)
            finally:
                assistant.extract = read
            staging = len(meter.statements) - sent

            options = [f["options"][0] for f in first["findings"] if f["options"] and f["kind"] != "dataset"]
            batch = client.post("/api/extract/apply", headers=editor, json={
                "draft_revision": first["draft_revision"], "choices": [{"option": option} for option in options]})
            made = batch.json() if batch.status_code == 200 else {}
            late = client.post("/api/extract/apply", headers=editor, json={
                "cs_id": made.get("change_set_id"), "draft_revision": first["draft_revision"],
                "choices": [{"option": options[0]}]}).status_code if made else None
            for cs in (mine, other, made.get("change_set_id")):
                if cs:
                    store.abandon_change_set(cs, "j.doe", "developer")
            detail = {"reading_statements": reading, "reread_statements": reread, "staging_statements": staging,
                      "staging_readings": len(readings), "digest_ms": digest_ms, "revision_after_a_write_ms": revision_ms,
                      "batch_options": len(options), "batch_status": batch.status_code,
                      "batch_proposals": len(made.get("proposals") or []), "late_status": late,
                      "error": staged.get("error")}
            return (reading > 0 and reread == 0 and same and unchanged and staging == 0 and len(readings) == 1
                    and len(staged.get("proposals") or []) == 1 and staged.get("change_set_id") == mine
                    and len(options) > 1 and batch.status_code == 200
                    and len({p["change_set_id"] for p in made["proposals"]}) == 1 and late == 409), detail

        @check("D-30 count grouped across a relationship", limit=1)
        def _():
            # A count grouped by a field one relationship away. The name is read in the model alone, for every
            # many-to-one relationship of the catalog; each statement joins its relationship once; one that names
            # no related field is the SQL it was; the answer is one statement with the row limit of any answer,
            # counting each row once; and what a stored query of that shape depends on is read without the source.
            from ihub_semantic.compiler import compile_query
            from ihub_semantic.deps import query_names, query_refs
            from ihub_semantic.runtime import ask_query
            from ihub_semantic.semantic_query import RowsQuery
            keeping = [(r, model.dataset(r["from"]), model.dataset(r["to"])) for r in model.all("relationship")
                       if r["cardinality"] == "many_to_one"]
            began = time.perf_counter()
            most = 0
            for r, home, other in keeping:
                grouped = RowsQuery(dataset=home["name"], count={"group_by": [f"{r['name']}.{other['fields'][0]['name']}"]})
                most = max(most, compile_query(grouped, model, "tsql")["sql"].upper().count(" JOIN "))
            compiled = time.perf_counter() - began
            own = child["fields"][0]["name"]
            plain_sql = compile_query(RowsQuery(dataset=child["name"], count={"group_by": [own]}), model, "tsql")["sql"]
            rel = next(r for r, home, _ in keeping if home["name"] == child["name"])
            parent = model.dataset(rel["to"])
            read = next(f["name"] for f in parent["fields"] if f["name"] not in rel["to_columns"])
            stored = {"type": "rows", "dataset": child["name"], "limit": 5000,
                      "count": {"group_by": [f"{rel['name']}.{read}"]}, "order_by": [{"by": f"{parent['name']}.{read}"}]}
            named = query_refs(model, stored)
            crossed = [name.crosses for name in query_names(model, stored)]
            resolving = len(meter.statements)
            answer = ask_query(stored, model)
            sent = [s.lower() for s in meter.statements]
            counted = sum(row[-1] for row in answer.get("rows") or [])
            detail = {"relationships": len(keeping), "most_joins": most, "compile_seconds": round(compiled, 2),
                      "plain_joins": plain_sql.upper().count(" JOIN "), "model_statements": resolving,
                      "statements": len(sent), "groups": answer.get("row_count"), "rows_counted": counted,
                      "error": answer.get("error")}
            return (len(keeping) >= 100 and most == 1 and " JOIN " not in plain_sql.upper() and resolving == 0
                    and compiled <= 0.05 * len(keeping) + 5 and crossed == [rel["name"]] * 2
                    and f"relationship:{rel['name']}" in named and model.field_ref(parent["name"], read) in named
                    and len(sent) == 1 and (" limit " in sent[0] or " top " in sent[0])
                    and answer.get("error") is None and counted == sf.CHILD_ROWS), detail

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
            # The search has the schema read in the background and does not wait for it. The checks after this one
            # count what the process holds and sends, so that read ends here.
            fresh.refresh()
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

        @check("D-39 a person's conversations", limit=0)
        def _():
            # One person with hundreds of conversations beside someone else's, and one of theirs at its longest
            # with questions of the longest a turn keeps. Their list is read a page at a time by position, a
            # conversation a page of turns at a time within a fixed size, and an answer shown again is one run.
            # Each sends the stores a fixed few statements whatever is kept, and nothing asks the source.
            from ihub_semantic import conversation_store, storage as stores
            kept = conversation_store.current()
            mine, had = {"X-User": "s.lee", "X-Role": "viewer"}, 250
            for person in ("s.lee", "a.other"):
                for n in range(had):
                    place = kept.begin(person, "answering", f"had-{n}", "1", question=f"Question {n} of {person}", domain=sf.DOMAIN)
                    kept.finish(person, "answering", f"had-{n}", "1", place.attempt, status="ok", outcome="ok", row_count=n)
            for n in range(conversation_store.TURNS_KEPT + 20):
                place = kept.begin("s.lee", "answering", "long", str(n), question="as long as a question is kept " * 1200,
                                   domain=sf.DOMAIN)
                kept.finish("s.lee", "answering", "long", str(n), place.attempt, status="ok", outcome="ok", row_count=n)
            asked = client.post("/api/ask", headers=mine, json={
                "domain": sf.DOMAIN, "question": f"How many {plain['label']} are there?", "session": "long", "turn": "last"}).json()
            meter.reset()  # the question was answered from the source; reading it again must not ask it
            engines = [stores.database("conversations", config.CONVERSATIONS_DB).engine,
                       stores.database("runs", config.RUNS_DB).engine, db.catalog_database().engine]
            sent = []

            def count(*_):
                sent.append(1)

            def read(path, **params):
                del sent[:]
                began = time.perf_counter()
                response = client.get(path, params=params, headers=mine)
                return response, {"statements": len(sent), "bytes": len(response.content),
                                  "ms": round((time.perf_counter() - began) * 1000)}
            for engine in engines:
                sa.event.listen(engine, "before_cursor_execute", count)
            try:
                first, found = read("/api/conversations")
                listed = {"first": found | {"items": len(first.json()["items"]), "total": first.json()["total"]}}
                page = first.json()
                for _ in range(3):
                    page = client.get("/api/conversations", params={"cursor": page["next"], "limit": 50}, headers=mine).json()
                deep, found = read("/api/conversations", cursor=page["next"], limit=50)
                listed["deep"] = found | {"items": len(deep.json()["items"]), "next": bool(deep.json()["next"])}
                narrowed, found = read("/api/conversations", q="QUESTION 24", domain=sf.DOMAIN)
                listed["narrowed"] = found | {"total": narrowed.json()["total"]}
                opened, found = read("/api/conversations/long", limit=50)
                turns = opened.json()["turns"]
                listed["opened"] = found | {"turns": len(turns), "total": opened.json()["total"], "last": turns[-1]["key"]}
                earlier, found = read("/api/conversations/long", limit=50, before=turns[0]["seq"])
                listed["earlier"] = found | {"turns": len(earlier.json()["turns"]),
                                             "ends": earlier.json()["turns"][-1]["seq"] == turns[0]["seq"] - 1}
                again, found = read("/api/conversations/long/turns/last")
                listed["answer"] = found | {"state": again.json()["state"], "same": again.json()["answer"]["rows"] == asked["rows"]}
                other, found = read("/api/conversations/had-1")
                listed["one"] = found | {"title": other.json()["title"]}
            finally:
                for engine in engines:
                    sa.event.remove(engine, "before_cursor_execute", count)
            listed["someone else's"] = client.get("/api/conversations/long", headers={"X-User": "a.other", "X-Role": "viewer"}).status_code
            sizes = {"first": 16 * 1024, "deep": 32 * 1024, "narrowed": 32 * 1024, "opened": PAGE_BYTES, "earlier": PAGE_BYTES,
                     "answer": 64 * 1024, "one": 4 * 1024}
            # A count and a page; a conversation, its count and a page; a turn, its run and what it rests on as
            # an answer reads that (D-20).
            statements = {"first": 2, "deep": 2, "narrowed": 2, "opened": 3, "earlier": 3, "answer": 8, "one": 3}
            return (listed["first"]["items"] == 30 and listed["first"]["total"] == had + 1
                    and listed["deep"]["items"] == 50 and listed["deep"]["next"]
                    # "Question 24", and "Question 240" to "Question 249", of this person alone.
                    and listed["narrowed"]["total"] == 11
                    # The conversation keeps its latest turns, and a page of the longest questions is a few of them.
                    and listed["opened"]["total"] == conversation_store.TURNS_KEPT and 1 <= listed["opened"]["turns"] <= 5
                    and listed["opened"]["last"] == "last" and 1 <= listed["earlier"]["turns"] <= 5 and listed["earlier"]["ends"]
                    and listed["answer"]["state"] == "recorded" and listed["answer"]["same"]
                    and listed["one"]["title"] == "Question 1 of s.lee" and listed["someone else's"] == 404
                    and all(listed[name]["bytes"] <= most for name, most in sizes.items())
                    and all(listed[name]["statements"] <= most for name, most in statements.items())), listed

        # The three checks after this share a deployment that lists as many repositories as it may, each as large as a
        # sync reads, and count the same: statements to the app's stores, the most bind parameters of one, requests
        # to GitHub, and bytes. None of them asks the source anything.
        import dataclasses
        import httpx
        from catalog_api import github, repositories
        from catalog_api.testing import TOKEN, GitHub
        from ihub_assets import Limits, read as read_files
        from ihub_assets.testing import Repository
        from ihub_semantic import accounting, asset_store, schema_store, storage as stores
        from ihub_semantic.investigation import evidence, history, plan as planning, run as running
        listed = [f"github.example.com/data/files-{n:02d}" for n in range(repositories.MOST)]
        listing = config.DATA_DIR / "repositories.json"
        listing.write_text(json.dumps({f"https://{name}": {"branch": "main", "tools": {
            "catalog/get_metric": "definition", "catalog/get_lineage": "lineage"}} for name in listed}), encoding="utf-8")
        os.environ.update({repositories.FILE: str(listing), github.TOKEN: TOKEN})
        files = agent_files()
        team = Repository(files)
        git = GitHub({listed[0]: team})
        github.use_transport(httpx.MockTransport(git))
        analyst = {"X-User": "s.lee", "X-Role": "viewer"}
        about, agent, skills = f"dataset:{hub['name']}", ".github/agents/steward-000.agent.md", [
            f".github/skills/explain-{n:03d}/SKILL.md" for n in range(planning.SKILLS)]
        # The catalog, conversations, runs, and the saved schema with the results of data checks.
        engines = {database.engine for database in (
            db.catalog_database(), stores.database("conversations", config.CONVERSATIONS_DB),
            stores.database("runs", config.RUNS_DB), stores.database("snapshot", config.DATA_DIR / schema_store.FILE))}
        binds: list[int] = []

        def counting(conn, cursor, statement, parameters, context, executemany):
            binds.append(max((len(row) for row in (parameters if executemany else [parameters])), default=0))

        def measured(call):
            """What a request answers with, and what it took."""
            del binds[:], git.asked[:]
            for engine in engines:
                sa.event.listen(engine, "before_cursor_execute", counting)
            began = time.perf_counter()
            try:
                response = call()
            finally:
                for engine in engines:
                    sa.event.remove(engine, "before_cursor_execute", counting)
            assert response.status_code == 200, response.text[:300]
            return response.json(), {"statements": len(binds), "binds": max(binds, default=0), "asked": len(git.asked),
                                     "bytes": len(response.content), "ms": round((time.perf_counter() - began) * 1000)}

        def within(took, **limits) -> bool:
            """Whether each request took no more statements and KB than this, and no statement too many parameters."""
            return took.keys() == limits.keys() and all(
                took[name]["statements"] <= statements and took[name]["bytes"] <= kb * 1024 and took[name]["binds"] <= 500
                for name, (statements, kb) in limits.items())

        @check("D-41 agent files", limit=0)
        def _():
            # A sync asks GitHub for the branch, the tree and each file once, or for the branch alone when nothing
            # moved, and writes many files to a statement. Pages and what a person can pick are bounded whatever the
            # repositories hold.
            def synced():
                return measured(lambda: client.post("/api/repositories/sync", json={"repository": listed[0]}, headers=editor))

            def get(path, headers=editor, **params):
                return measured(lambda: client.get(path, params=params, headers=headers))
            took = {}
            first, took["sync"] = synced()
            same, took["same"] = synced()
            files[skills[0]] += "End with what is not known.\n"
            team.commit(files)
            later, took["changed"] = synced()
            # The other repositories hold as much.
            whole = read_files(team, team.resolve("main"), Limits())
            for name in listed[1:]:
                asset_store.publish(name, asset_store.begin(name, "j.doe"), branch="main", by="j.doe", inventory=whole)
            stand, took["repositories"] = get("/api/repositories")
            page, took["page"] = get("/api/assets")
            for _ in range(3):
                page, took["deep"] = get("/api/assets", cursor=page["next"], limit=200)
            searched, took["searched"] = get("/api/assets", q="EXPLAIN-00", by="state")
            key = asset_store.key_of("skill", skills[0])
            opened, took["opened"] = get(f"/api/assets/{key}", repository=listed[0])
            offered, took["choices"] = get("/api/investigations/choices", analyst, ref=about)
            found = {"changes": [list(one["changes"].values()) for one in (first, same, later)], "github": [took[name]["asked"] for name in took],
                     "repositories": [len(stand["items"]), len(stand["items"][1]["snapshot"]["changed"])],
                     "deep": len(page["items"]), "total": page["total"], "searched": searched["total"], "opened": opened["related_total"],
                     "choices": [len(offered["agents"]), offered["agents_total"], len(offered["skills"]), offered["skills_total"]]}
            ok = (found["changes"] == [[1000, 0, 0], [0, 0, 0], [0, 1, 0]] and found["github"] == [1002, 1, 1002] + [0] * 6
                  and found["repositories"] == [repositories.MOST, asset_store.LISTED_CHANGES]
                  # What a skill brings in is shown with it and not in lists.
                  and found["deep"] == 200 and found["total"] == 625 * repositories.MOST and found["searched"] == 10 * repositories.MOST
                  and found["opened"] == 3 and found["choices"] == [100, 297 * repositories.MOST, 100, 125 * repositories.MOST]
                  and within(took, sync=(45, 16), same=(6, 1), changed=(45, 16), repositories=(4, 256), page=(4, 32), deep=(4, 128),
                             searched=(4, 32), opened=(4, 16), choices=(10, 64)))
            return ok, {"took": took, "found": found}

        @check("D-42 an investigation", limit=0)
        def _():
            # The dataset with 200 relationships, asked about with a skill, its references and the instructions of 8
            # folders. The definitions shrink to the room these leave, and what the model asks for beyond its reads is
            # refused. With more skills than fit, nothing is cut: the run is refused.
            wide = max(model.datasets(), key=lambda d: len(d["fields"]))
            near = [f"relationship:{rel['name']}" for rel, _ in model.relationships_of(hub["name"])]
            asked = {"ref": about, "repository": listed[0], "agent": agent, "skills": skills[:1],
                     "targets": [f"area-{n:03d}/reports/query.sql" for n in range(8)]}
            reads = [("read_definition", f"dataset:{wide['name']}"), ("read_lineage", about), ("read_definition", near[-1]), ("read_definition", near[-2])]
            fake = FakeChatModel([
                ChatResponse(Message("assistant", tool_calls=tuple(ToolCall(f"r{n}", tool, json.dumps({"id": ref})) for n, (tool, ref) in enumerate(reads)))),
                ChatResponse(Message.from_text("assistant", json.dumps({"statements": [
                    {"text": "One row is one party.", "cites": [about, evidence.LINEAGE + about]}], "open_points": []})))])
            took, http = {}, TestClient(app)
            with ai.use(dataclasses.replace(ai.current(), chat=fake)):
                plan, took["preview"] = measured(lambda: http.post("/api/investigations/preview", json=asked, headers=analyst))
                run, took["run"] = measured(lambda: http.post("/api/investigations", headers=analyst, json=asked | {
                    "question": "What does one row stand for?", "fingerprint": plan["fingerprint"], "key": "scale"}))
                meter = accounting.TokenAccountant("investigation")
                capacity, sent = meter.limits.capacity(meter.profile, tools=True), [meter.estimate(request).tokens for request in fake.requests]
                more, took["more"] = measured(lambda: http.post("/api/investigations/preview", headers=analyst, json=asked | {"skills": skills}))
                refused = http.post("/api/investigations", headers=analyst, json=asked | {
                    "skills": skills, "question": "What does one row stand for?", "fingerprint": more["fingerprint"], "key": "more"})
            told = fake.requests[0].messages[0].text
            found = {"blocking": plan["blocking"], "files": len(plan["files"]),
                     "whole": all(files[one["path"]].rpartition("---\n")[2] in told for one in plan["files"]),
                     "excluded": [len(plan["excluded"]), plan["excluded_total"]], "evidence": len(plan["evidence"]), "links": [len(plan["links"]), plan["links_total"]],
                     "requests": sent, "capacity": capacity, "results": [len(message.text.encode()) for message in fake.requests[-1].messages if message.role == "tool"],
                     "most": meter.limits.tool_result_bytes, "status": run["status"], "reads": [one["status"] for one in run["reads"]],
                     "verified": [one["verified"] for one in run["statements"]],
                     "more": [[one["code"] for one in more["blocking"]], len(more["files"]), more["size"]["tokens"], refused.status_code, refused.json()["kind"]]}
            ok = (not found["blocking"] and found["files"] == 15 and found["whole"] and found["excluded"] == [planning.EXCLUDED, 192]
                  and found["evidence"] == evidence.SUPPLIED and found["links"][0] == evidence.LINKED and found["links"][1] > 200
                  and len(sent) == 2 and max(sent) <= capacity and max(found["results"]) <= found["most"]
                  and found["status"] == "ok" and found["reads"] == ["read"] * 3 + ["refused"] and found["verified"] == [True]
                  and found["more"][0] == ["too_large"] and found["more"][1] == 31 and found["more"][2] > capacity and found["more"][3:] == [409, "blocked"]
                  and within(took, preview=(25, 48), run=(60, 32), more=(25, 48)))
            return ok, {"took": took, "found": found}

        @check("D-43 a person's investigations", limit=0)
        def _():
            # One person with hundreds of them beside someone else's, and one at its longest whose open points all
            # went to their owners. A list is a page read by position, without what the runs used or answered.
            with ai.use(dataclasses.replace(ai.current(), chat=FakeChatModel())):
                plan = planning.make(model, planning.Asked(about, listed[0], agent, tuple(skills[:1])),
                                     planning.Files(asset_store.standing(listed[:1])[listed[0]].snapshot, {"catalog/get_metric": "definition"}))
            had, before = 250, client.get("/api/investigations", headers=analyst).json()["total"]
            for person, name, many in (("s.lee", "lee", had), ("a.other", "other", 25)):
                for n in range(many):
                    history.begin(person, f"had-{n}", "asked", f"RUN-{name}-{n}", plan=plan, model=model, question=f"Question {n} of {name}")
                    history.finish(person, f"RUN-{name}-{n}", "ok", {})
            cited = [one.id for one in plan.evidence]
            question = [store.create_question(about, "s.lee", "business_owner", f"Open point {n}")["id"] for n in range(planning.GAPS + running.POINTS)]
            history.begin("s.lee", "long", "asked", "RUN-long", plan=plan, model=model, question="as long as a question may be " * 68)
            history.finish("s.lee", "RUN-long", "ok", {
                "statements": [{"text": "s" * running.STATEMENT_CHARS, "cites": cited, "missing": [], "verified": True}] * running.STATEMENTS,
                "open_points": [{"text": "o" * running.POINT_CHARS, "about": about, "label": hub["label"], "kind": "model", "role": "business_owner",
                                 "question": one} for one in question]})

            def get(path="/api/investigations", **params):
                return measured(lambda: client.get(path, params=params, headers=analyst))
            took = {}
            first, took["first"] = get()
            page = first
            for _ in range(2):
                page, took["deep"] = get(cursor=page["next"], limit=100)
            narrowed, took["narrowed"] = get(q="QUESTION 24", ref=about)
            whole, took["opened"] = get("/api/investigations/RUN-long")
            found = {"first": [len(first["items"]), first["total"] - before, first["items"][0]["id"]], "deep": len(page["items"]),
                     "narrowed": narrowed["total"], "opened": [len(whole["statements"]), sum(bool(one["question"]) for one in whole["open_points"]), len(whole["names"])],
                     "someone else's": client.get("/api/investigations/RUN-other-1", headers=analyst).status_code}
            ok = (found["first"] == [history.PAGE_SIZE, had + 1, "RUN-long"] and found["deep"] == 100
                  # "Question 24", and "Question 240" to "Question 249", of this person alone.
                  and found["narrowed"] == 11 and found["opened"] == [running.STATEMENTS, len(question), len(cited)] and found["someone else's"] == 404
                  and within(took, first=(4, 16), deep=(4, 48), narrowed=(4, 16), opened=(8, 256)))
            return ok, {"took": took, "found": found}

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
                found["locate"] = statements(lambda: client.get(f"/api/proposals/{proposal}/location"))
                found["decide"] = statements(lambda: client.post(f"/api/proposals/{proposal}/decide", headers=reviewer,
                                                                 json={"decision": "accept"}))
                store.abandon_change_set(draft, "j.doe", "developer")
                # Every dataset of the catalog changed in one change set, and accepted together (D-40).
                bulk = store.create_change_set("Scale accept", "j.doe")["id"]
                store.stage(bulk, [{"kind": "dataset", "id": d["name"], "after": {**d, "description": "Counted"}}
                                   for d in store.published_model().datasets()], channel="ui", author="j.doe")
                shown = [p["id"] for p in store.list_proposals(bulk)]
                found["accept_all"] = statements(lambda: client.post(f"/api/changesets/{bulk}/accept", headers=reviewer,
                                                                     json={"proposals": shown}))
                store.abandon_change_set(bulk, "j.doe", "developer")
            finally:
                sa.event.remove(engine, "before_cursor_execute", count)
            limits = {"accept_all": 25, "index": 4, "dataset": 4, "search": 4, "ask": 4, "edit": 12, "changesets": 4, "locate": 1, "decide": 12}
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


def dictionary_main():
    """The checks of starting a catalog from a data dictionary (`IMPORTING`), on a catalog that starts empty."""
    import csv
    import dataclasses
    import io
    from fastapi.testclient import TestClient
    import sqlalchemy as sa
    from ihub_core import ChatResponse, Message, Usage
    from ihub_core.testing import FakeChatModel
    from ihub_semantic import ai, config, db, gapfill, imports, seed, store, trust
    from ihub_semantic.budgets import DescribingBudget
    from ihub_semantic.sources import active_source
    from catalog_api.app import app

    source = active_source()
    seed.ensure_seeded()
    began = time.perf_counter()
    tables = source.discover()
    by_name = {t["name"]: t for t in tables}
    widest = max(tables, key=lambda t: len(t["columns"]))
    # The tables the reference catalog models, less one: with the widest table of the source, which that
    # catalog leaves out, the import ends at the reference size.
    modelled = [body["source"].split(".")[-1] for kind, body in sf.catalog_elements(tables, source.foreign_keys())
                if kind == "dataset"]
    rest = [name for name in modelled if name != widest["name"]][:sf.DATASETS - 1]
    spare = next(name for name in sorted(by_name) if name not in modelled and name != widest["name"])
    meter = Meter(source)
    results: dict[str, dict] = {}
    check = checker(meter, results)
    editor = {"X-User": "j.doe", "X-Role": "developer"}
    made: dict[str, str] = {}  # the import each file became

    def file_of(domain, names):
        """A dictionary of these tables as a CSV file: every column labelled, two in three described."""
        out = io.StringIO()
        rows = csv.writer(out)
        rows.writerow(["Type", "Domain", "Table", "Column", "Label", "Description"])
        rows.writerow(["domain", domain, "", "", domain, "What the scale checks import."])
        n = 0
        for name in names:
            rows.writerow(["table", domain, name, "", name.replace("_", " ").title()[:100], f"One row for each of {name}."])
            for column in by_name[name]["columns"]:
                n += 1
                rows.writerow(["column", domain, name, column["name"], column["name"].replace("_", " ").title(),
                               f"What {column['name']} holds." if n % 3 else ""])
        return out.getvalue().encode()

    engine = db.catalog_database().engine
    sent: list[int] = []  # the bind parameters of each statement sent to the catalog's store

    def count(conn, cursor, statement, parameters, context, executemany):
        sent.append(max((len(row) for row in (parameters if executemany else [parameters])), default=0))
    sa.event.listen(engine, "before_cursor_execute", count)

    def window():
        seen = list(sent)
        del sent[:]
        return seen

    def reply(request):
        """A model that writes every text it is asked for, within the rules a reply is checked against."""
        asked = json.loads(request.messages[-1].text)

        def texts(entry):
            name = entry["name"].replace("_", " ")
            written = {"label": f"{name.title()[:50]} (AI)", "description": f"What {name[:200]} holds, as a model read it.",
                       "row_meaning": f"One {name[:150]} record", "synonyms": [f"{name[:30]} alias"]}
            return {attribute: written[attribute] for attribute in entry["write"]}
        out = {"dataset": texts(asked["dataset"]), "fields": {entry["name"]: texts(entry) for entry in asked["fields"]}}
        return ChatResponse(Message.from_text("assistant", json.dumps(out)), Usage(900, 120))

    with TestClient(app) as client:
        for _ in range(600):  # Let the discovery started at startup save the schema an import is matched in.
            state = client.get("/api/status").json().get("discovery", {}).get("state")
            if state in (None, "ready", "error"):
                break
            time.sleep(0.1)
        # The store's statements are counted for one request at a time, so the indexer, which writes the
        # word index after every change, is stopped (D-21 counts its work).
        client.app_state["services"].index.stop(timeout=120)

        def upload(path, content, title, **options):
            return client.post(f"/api/dictionary/{path}", files={"file": (title, io.BytesIO(content))},
                               data={"options": json.dumps(options)}, headers=editor)

        def imported(title, domain, names):
            """Check a dictionary of these tables, then import and publish it: what each sent the store."""
            content = file_of(domain, names)
            window()
            start = time.perf_counter()
            checked = upload("check", content, title)
            reading, check_s = window(), time.perf_counter() - start
            report = checked.json()
            start = time.perf_counter()
            done = upload("import", content, title, token=report.get("token"))
            writing, import_s = window(), time.perf_counter() - start
            body = done.json()
            made[title] = (body.get("import") or {}).get("id")
            return content, report, body, {
                "status": [checked.status_code, done.status_code], "rows": (report.get("file") or {}).get("rows"),
                "file_bytes": len(content),
                "check": {"statements": len(reading), "most_binds": max(reading, default=0),
                          "bytes": len(checked.content), "seconds": round(check_s, 2)},
                "import": {"statements": len(writing), "most_binds": max(writing, default=0),
                           "bytes": len(done.content), "seconds": round(import_s, 2)}}

        @check("D-31 a table of 1,000 columns", limit=0)
        def _():
            content, report, body, found = imported("wide.csv", "Wide table", [widest["name"]])
            dataset = store.published_model().datasets()[0]
            whole = client.get(f"/api/model/dataset/{dataset['name']}")
            # Everything this connection can see is more than a catalog is built for: counted, and held back.
            everything = report["scopes"]["everything"]
            window()
            refused = upload("import", content, "wide.csv", scope="everything")
            found |= {"fields": len(dataset["fields"]), "dataset_bytes": len(whole.content),
                      "unreviewed": body["import"]["summary"]["unreviewed"],
                      "everything": {key: everything[key] for key in ("datasets", "fields", "over_limit")},
                      "refused": refused.status_code, "refused_statements": len(window()),
                      "version": store.published_version()}
            # The domain, the dataset and each of its fields are written and marked in statements of many
            # rows: a statement for each twenty definitions at most, none over 500 parameters.
            return (found["status"] == [200, 200] and found["fields"] == len(widest["columns"]) >= 1000
                    and found["unreviewed"] == found["fields"] + 2
                    and found["check"]["statements"] <= 12 and found["check"]["bytes"] <= PAGE_BYTES
                    and found["import"]["statements"] <= 40 + found["unreviewed"] // 20
                    and max(found["check"]["most_binds"], found["import"]["most_binds"]) <= 500
                    and found["dataset_bytes"] <= 1024 * 1024
                    and everything["over_limit"] and everything["datasets"] > config.DICTIONARY_MAX_DATASETS
                    and found["refused"] == 400 and found["refused_statements"] <= 12 and found["version"] == 1), found

        @check("D-31 dictionary import", limit=0)
        def _():
            content, report, body, found = imported("reference.csv", "Scale", rest)
            model = store.published_model()
            # Checked again, the same file changes nothing and reads no more than it did.
            window()
            again = upload("check", content, "reference.csv")
            second = window()
            # A table more than a catalog is built for: the check asks for less, and the import writes nothing.
            more = file_of("Scale", rest + [spare])
            over = upload("check", more, "more.csv").json()
            window()
            refused = upload("import", more, "more.csv")
            found |= {"datasets": len(model.datasets()), "fields": sum(len(d["fields"]) for d in model.datasets()),
                      "relationships": len(model.all("relationship")), "unreviewed": body["import"]["summary"]["unreviewed"],
                      "again": {"statements": len(second), "most_binds": max(second, default=0),
                                "nothing": again.json()["plan"]["nothing"], "bytes": len(again.content)},
                      "over": {"over_limit": over["scopes"]["dictionary"]["over_limit"], "blocked": bool(over["blocked"]),
                               "refused": refused.status_code, "refused_statements": len(window())},
                      "version": store.published_version()}
            return (found["status"] == [200, 200] and found["datasets"] == sf.DATASETS and found["fields"] >= sf.FIELDS
                    and found["relationships"] > 0
                    and found["check"]["statements"] <= 12 and found["check"]["bytes"] <= PAGE_BYTES
                    and found["import"]["statements"] <= 40 + found["unreviewed"] // 20
                    and found["import"]["bytes"] <= 64 * 1024
                    and max(found["check"]["most_binds"], found["import"]["most_binds"]) <= 500
                    and found["again"]["nothing"] and found["again"]["statements"] <= 12
                    and found["again"]["bytes"] <= PAGE_BYTES
                    and found["over"] == {"over_limit": True, "blocked": True, "refused": 400,
                                          "refused_statements": found["over"]["refused_statements"]}
                    and found["over"]["refused_statements"] <= 12 and found["version"] == 2), found

        @check("D-33 fill-in", limit=0)
        def _():
            model = store.published_model()
            datasets = model.datasets()
            marks = store.unreviewed("dataset", [dataset["name"] for dataset in datasets])
            # Every prompt a fill-in of this catalog sends, built without a model.
            largest = calls = 0
            for dataset in datasets:
                lacking = gapfill.gaps(dataset, marks, reviewed=False)
                if not lacking:
                    continue
                pieces = gapfill.parts(dataset, lacking)
                calls += len(pieces)
                for number, piece in enumerate(pieces, 1):
                    asked = {name: lacking[name] for name in piece} | ({"": lacking[""]} if number == 1 and lacking.get("") else {})
                    system, user = gapfill.prompt(model, dataset, lacking, asked, (number, len(pieces)))
                    largest = max(largest, len(system) + len(user))
            chat = FakeChatModel(reply)
            found = {"prompts": calls, "largest_prompt_chars": largest}
            with ai.use(dataclasses.replace(ai.current(), chat=chat, describing=DescribingBudget(max_model_calls=40))):
                # The 1,000-column table: a call for each 60 columns, as the estimate said.
                told = gapfill.estimate_job(imports.get(made["wide.csv"]))
                window()
                start = time.perf_counter()
                gapfill.work(gapfill.start("j.doe", "developer", import_id=made["wide.csv"])["id"])
                wrote, took = window(), time.perf_counter() - start
                wide = imports.get(made["wide.csv"])
                found["wide"] = {"estimate": {key: told[key] for key in ("datasets", "definitions", "attributes", "calls", "input_tokens", "output_tokens")},
                                 "state": wide["fill_state"], "calls": wide["fill"]["calls"], "written": wide["fill"]["written"],
                                 "discarded": wide["fill"]["discarded"], "requests": len(chat.requests),
                                 "largest_request_chars": max(sum(len(m.text) for m in r.messages) for r in chat.requests),
                                 "statements": len(wrote), "most_binds": max(wrote, default=0), "seconds": round(took, 2)}
                # The reference import: a go ends at its budget of calls, and says what is left.
                told = gapfill.estimate_job(imports.get(made["reference.csv"]))
                before = len(chat.requests)
                window()
                start = time.perf_counter()
                gapfill.work(gapfill.start("j.doe", "developer", import_id=made["reference.csv"])["id"])
                wrote, took = window(), time.perf_counter() - start
                record = imports.get(made["reference.csv"])
                fill = record["fill"]
                found["reference"] = {"estimate": {key: told[key] for key in ("datasets", "definitions", "attributes", "calls", "input_tokens", "output_tokens", "goes")},
                                      "state": record["fill_state"], "calls": fill["calls"], "requests": len(chat.requests) - before,
                                      "total": fill["total"], "done": fill["done"], "left": fill["left"], "written": fill["written"],
                                      "discarded": fill["discarded"], "failed": fill["failed"], "versions": len(fill["versions"]),
                                      "statements": len(wrote), "most_binds": max(wrote, default=0), "seconds": round(took, 2)}
            wide, reference = found["wide"], found["reference"]
            most = len(gapfill.SYSTEM) + gapfill.PART_CHARS + gapfill.OTHERS_CHARS + gapfill.JOINS * 240 + 2 * gapfill.HEAD_CHARS
            # What a call is sent does not grow with the table, a job makes the calls its estimate said, a go
            # ends at its budget with nothing lost, and describing a dataset costs the store a fixed few
            # statements whatever the catalog holds.
            return (calls >= len(datasets) and largest <= most and wide["largest_request_chars"] <= most
                    and wide["state"] == "done" and wide["calls"] == wide["requests"] == wide["estimate"]["calls"]
                    and wide["written"] == wide["estimate"]["attributes"] > 0 and wide["discarded"] == 0
                    and wide["statements"] <= 60 + wide["written"] // 5 and wide["most_binds"] <= 500
                    and reference["state"] == "budget" and reference["calls"] == reference["requests"] == 40
                    and reference["total"] == reference["estimate"]["datasets"] == reference["done"] + reference["left"]
                    and reference["left"] > 0 and reference["versions"] >= 1 and reference["failed"] == 0
                    and reference["estimate"]["goes"] == -(-reference["estimate"]["calls"] // 40)
                    and reference["statements"] <= 60 + 30 * reference["done"] and reference["most_binds"] <= 500), found

        @check("D-32 unreviewed marks")
        def _():
            model = store.published_model()
            wide = next(d for d in model.datasets() if d["source"].split(".")[-1] == widest["name"])
            marks = sum(row["count"] for row in store.unreviewed_counts())
            window()
            index = client.get("/api/model")
            index_sent = window()
            listed = index.json()
            review = client.get("/api/review", headers=editor)
            review_sent = window()
            whole = client.get(f"/api/model/dataset/{wide['name']}")
            whole_sent = window()
            asked = client.post("/api/ask", headers=editor, json={"domain": wide["domain"], "question": f"Show {wide['label']}"})
            ask_sent = window()
            trusted = asked.json().get("trust") or {}
            some = [f"dataset:{d['name']}/fields/{f['name']}" for d in model.datasets() if d["name"] != wide["name"]
                    for f in d["fields"]][:store.REVIEWED_AT_ONCE]
            window()
            several = client.post("/api/review", headers=editor, json={"refs": some})
            several_sent = window()
            nested = client.post("/api/review", headers=editor, json={"refs": [f"dataset:{wide['name']}"], "nested": True})
            nested_sent = window()
            too_many = client.post("/api/review", headers=editor, json={"refs": some + ["dataset:none"]}).status_code
            after = client.get("/api/review", headers=editor).json()
            found = {"marks": marks, "index": {"bytes": len(index.content), "statements": len(index_sent),
                                               "nested_refs": sum("/" in ref for ref in listed["certifications"]),
                                               "wide_parts": listed["certifications"].get(f"dataset:{wide['name']}", {}).get("parts")},
                     "review": {"bytes": len(review.content), "statements": len(review_sent), "unreviewed": review.json()["unreviewed"],
                                "total": review.json()["total"]},
                     "dataset": {"bytes": len(whole.content), "statements": len(whole_sent)},
                     "ask": {"status": asked.status_code, "statements": len(ask_sent), "trust_bytes": len(json.dumps(trusted)),
                             "definitions": len(trusted.get("definitions") or []), "counts": trusted.get("counts"), "listed": trust.LISTED},
                     "several": {"status": several.status_code, "cleared": several.json().get("cleared"), "statements": len(several_sent),
                                 "most_binds": max(several_sent, default=0), "bytes": len(several.content)},
                     "nested": {"status": nested.status_code, "cleared": nested.json().get("cleared"), "statements": len(nested_sent),
                                "most_binds": max(nested_sent, default=0)},
                     "too_many": too_many, "after": after["unreviewed"]}
            # The index counts a dataset's unreviewed fields and lists none of them, the totals are one small
            # response, an answer names a bounded number of definitions, and marking 500 definitions or a
            # dataset of 1,000 fields reviewed is a fixed few statements.
            return (found["index"]["bytes"] <= 1024 * 1024 and found["index"]["statements"] <= 4
                    and found["index"]["nested_refs"] == 0
                    and (found["index"]["wide_parts"] or {}).get("unreviewed") == len(wide["fields"])
                    and found["review"]["bytes"] <= 16 * 1024 and found["review"]["statements"] <= 4
                    and found["review"]["unreviewed"] == marks
                    and found["dataset"]["bytes"] <= 1024 * 1024 and found["dataset"]["statements"] <= 4
                    and found["ask"]["status"] == 200 and found["ask"]["statements"] <= 6
                    and 1 <= found["ask"]["definitions"] <= trust.LISTED and found["ask"]["trust_bytes"] <= 16 * 1024
                    and found["ask"]["counts"]["unreviewed"] >= 1
                    and found["several"]["cleared"] == store.REVIEWED_AT_ONCE and found["several"]["statements"] <= 16
                    and found["nested"]["cleared"] == len(wide["fields"]) + 1 and found["nested"]["statements"] <= 12
                    and max(found["several"]["most_binds"], found["nested"]["most_binds"]) <= 500
                    and too_many == 422 and found["after"] == marks - found["several"]["cleared"] - found["nested"]["cleared"]), found

        # What the import made, before tables are picked on top of it.
        model = store.published_model()
        setup = {"tables": len(tables), "widest": len(widest["columns"]), "datasets": len(model.datasets()),
                 "fields": sum(len(d["fields"]) for d in model.datasets()), "relationships": len(model.all("relationship")),
                 "seconds": round(time.perf_counter() - began, 1)}

        @check("D-34 publishing picked tables", limit=0)
        def _():
            domain = "picked"
            opened = store.create_change_set("A domain to pick tables into", "r.kim")["id"]
            store.add_proposal(opened, "domain", domain, after={"name": domain, "label": "Picked"}, channel="ui", author="r.kim")
            for proposal in store.list_proposals(opened):
                store.decide_proposal(proposal["id"], "accept", "r.kim", "reviewer")
            store.publish_change_set(opened, "r.kim")
            before = len(store.published_model().datasets())

            def names():
                window()
                start = time.perf_counter()
                answer = client.get("/api/technical/table-names", params={"domain": domain}, headers=editor)
                return answer, window(), round(time.perf_counter() - start, 3)

            def post(path, **body):
                window()
                start = time.perf_counter()
                answer = client.post(f"/api/technical/datasets{path}", json={"domain": domain, **body}, headers=editor)
                return answer, window(), round(time.perf_counter() - start, 2)

            # The catalog holds what it is built for: "select all" ticks nothing, and five tables are refused.
            full = names()[0].json()
            over, over_sent, _ = post("/check", tables=[table["name"] for table in tables[:5]])
            limit = config.DICTIONARY_MAX_DATASETS
            # An operator makes room for 500 more, and someone ticks every table the catalog has room for.
            config.DICTIONARY_MAX_DATASETS = before + 500
            try:
                offered, offered_sent, offered_s = names()
                picked = offered.json()["names"]
                checked_, reading, check_s = post("/check", tables=picked)
                report = checked_.json()
                done, writing, publish_s = post("", tables=picked, token=report.get("token"))
                body = done.json()
                again, second, _ = post("/check", tables=picked)
                left = names()[0].json()
            finally:
                config.DICTIONARY_MAX_DATASETS = limit
            after = store.published_model()
            summary = (body.get("import") or {}).get("summary") or {}
            found = {
                "tables": len(tables),
                "full": {"names": len(full["names"]), "total": full["total"], "room": full["room"]},
                "over": {"blocked": bool(over.json().get("blocked")), "statements": len(over_sent)},
                "offered": {"names": len(picked), "total": offered.json()["total"], "room": offered.json()["room"],
                            "bytes": len(offered.content), "statements": len(offered_sent), "seconds": offered_s},
                "check": {"status": checked_.status_code, "create": (report.get("plan") or {}).get("create"),
                          "statements": len(reading), "most_binds": max(reading, default=0), "bytes": len(checked_.content),
                          "seconds": check_s},
                "publish": {"status": done.status_code, "statements": len(writing), "most_binds": max(writing, default=0),
                            "bytes": len(done.content), "seconds": publish_s, "unreviewed": summary.get("unreviewed"),
                            "made": len(summary.get("made") or [])},
                "again": {"nothing": (again.json().get("plan") or {}).get("nothing"), "skipped": again.json()["skipped"]["count"],
                          "listed": len(again.json()["skipped"]["items"]), "statements": len(second), "bytes": len(again.content)},
                "left": {"names": len(left["names"]), "total": left["total"], "room": left["room"]},
                "datasets": [before, len(after.datasets())], "relationships": len(after.all("relationship")),
                "origins": sorted({mark["origin"] for mark in store.unreviewed("dataset", summary.get("made") or []).values()}),
            }
            # Ticking every table reads names alone, a check of 500 tables reads the saved schema and a fixed
            # few statements of the store, publishing them is statements of many rows, and no statement goes to
            # the source.
            return (found["full"] == {"names": 0, "total": len(tables), "room": 0}
                    and found["over"]["blocked"] and found["over"]["statements"] <= 12
                    and found["offered"]["names"] == found["offered"]["room"] == 500
                    and found["offered"]["total"] == len(tables) and found["offered"]["bytes"] <= 64 * 1024
                    and found["offered"]["statements"] <= 4
                    and found["check"]["status"] == 200 and found["check"]["create"]["dataset"] == 500
                    and found["check"]["statements"] <= 12 and found["check"]["bytes"] <= PAGE_BYTES
                    and found["publish"]["status"] == 200 and found["publish"]["made"] == 500
                    and found["publish"]["statements"] <= 40 + found["publish"]["unreviewed"] // 20
                    and found["publish"]["bytes"] <= 128 * 1024
                    and max(found["check"]["most_binds"], found["publish"]["most_binds"]) <= 500
                    and found["again"]["nothing"] and found["again"]["skipped"] == 500 and found["again"]["listed"] <= 50
                    and found["again"]["statements"] <= 12 and found["again"]["bytes"] <= PAGE_BYTES
                    and found["left"] == {"names": 0, "total": len(tables) - 500, "room": 0}
                    and found["datasets"] == [before, before + 500] and found["origins"] == ["source"]), found
    print(json.dumps({"setup": setup, "results": results}))


# ---------------------------------------------------------------- pytest side

def checked(tmp_path_factory, *arguments) -> dict:
    """What the checks found, run in a process of their own with a catalog of their own."""
    path = sf.cached_sqlite(PROFILE)
    env = dict(os.environ, CATALOG_PROFILE="local", CATALOG_SOURCE="sqlite", CATALOG_SQLITE_PATH=str(path),
               CATALOG_DATA_DIR=str(tmp_path_factory.mktemp("scale-data")), CATALOG_STORE="sqlite")
    run = subprocess.run([sys.executable, __file__, *arguments], cwd=PATHS.home, env=env, capture_output=True,
                         text=True, timeout=1800 if PROFILE == "reference" else 600)
    assert run.returncode == 0, run.stderr[-6000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    """The checks on a published catalog of the reference size, and those of an import into an empty one."""
    whole, started = checked(tmp_path_factory), checked(tmp_path_factory, "dictionary")
    assert set(started["results"]) == set(IMPORTING)
    return {"setup": whole["setup"], "imported": started["setup"], "results": whole["results"] | started["results"]}


def test_the_catalog_has_the_reference_size(outcome):
    setup = outcome["setup"]
    assert setup["datasets"] == sf.DATASETS and setup["tests"] == sf.TESTS
    assert setup["relationships"] == sf.RELATIONSHIPS
    assert setup["fields"] >= 0.9 * sf.FIELDS
    assert setup["tables"] == len(sf.layout(*sf.PROFILES[PROFILE])["tables"])


def test_an_import_reaches_the_reference_size(outcome):
    made = outcome["imported"]
    assert made["datasets"] == sf.DATASETS and made["fields"] >= sf.FIELDS and made["widest"] >= 1000
    assert made["tables"] == outcome["setup"]["tables"]


def test_every_check_is_listed(outcome):
    assert set(outcome["results"]) == set(CHECKS)


@pytest.mark.parametrize("check", [
    pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=f"{name.split()[0]}: {why}")) if why else name
    for name, why in CHECKS.items()])
def test_scale(outcome, check):
    result = outcome["results"][check]
    assert result["ok"], result


if __name__ == "__main__":
    dictionary_main() if sys.argv[1:] == ["dictionary"] else main()
