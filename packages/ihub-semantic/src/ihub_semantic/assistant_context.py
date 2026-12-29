"""Assemble scoped catalog evidence and recent conversation within model token capacity."""

from __future__ import annotations

import json
import re

from sqlalchemy.exc import SQLAlchemyError

from ihub_core import ChatRequest, Message, ToolSpec
from .accounting import TokenAccountant

from . import conversation, refs, retrieval, store
from .extract import bound_dataset, tables_named
from .model import Model, field_column
from .sources import SourceNotReady, SourceTimeout, active_source, dialect_name


CANDIDATES = 8  # Catalog candidates offered beyond the selection and its required dependencies, one an object.
ALSO_MATCHED = 5  # other hits of a candidate's object that are named on it instead of taking a slot
PROPOSALS = 20  # proposals of the change set told in full: those about what the turn concerns; the rest are counted
PROSE = ("description", "ai_context")  # what a shortened definition leaves to get_element
SHORTENED = ("## Shortened definitions\nSome required definitions below are shortened to fit the context budget: "
             "without prose, to names, or to counts. Call get_element with a definition's ref for all of it.")
# Shorter renderings of a required definition, tried in turn when the whole definitions do not fit the budget.
LEVELS = ("whole", "key_fields", "names_only", "counts_only")
NAMED_TABLES = 12  # tables of the turn's query that are looked up by name; the rest are listed
NAMED_RELATIONSHIPS = 12  # relationships between those tables' datasets that go in with them
NAMED_WHOLE_CHARS = 4000  # a named dataset larger than this starts at `key_fields`: the fields the SQL names
SQL_CHARS = 20_000  # a longer message is not read for a query; the workbench carries long SQL
SQL_TURNS = 3  # user messages, newest first, read for the query a follow-up still means
SCHEMA_WAIT_S = 0.5  # how long a turn waits for a first schema read in progress before it goes on without it
_FENCED = re.compile(r"```[\w+-]*\n(.*?)```", re.S)
_STATEMENT = re.compile(r"^[ \t]*(?:select|with)\b", re.I | re.M)


def proposal_title(pid: str) -> str:
    """The section heading also identifies this proposal in recorded assistant runs."""
    return f"Active change set proposal {pid}"


def _selection_ref(selection: dict | None) -> str | None:
    if not selection or not selection.get("kind") or not selection.get("id"):
        return None
    return refs.make(selection["kind"], selection["id"]) + (
        "/" + selection["sub"] if selection.get("sub") else "")


def _dependencies(model: Model, ref: str) -> list[tuple[str, dict]]:
    """Definitions required to understand the selected object; no similarity cutoff."""
    from .deps import dependencies

    found: dict[str, dict] = {}
    visited = {ref}

    def visit(target: str, depth: int):
        if target in visited:
            return
        visited.add(target)
        body = refs.body_of(model, target)
        if body is None:
            return
        found[target] = body
        if depth:
            kind = refs.parse(target)[0]
            for dep in dependencies(model, kind, body):
                visit(dep, depth - 1)

    kind, eid, sub, _ = refs.parse(ref)
    body = refs.body_of(model, ref)
    if not body:
        return []
    if kind == "dataset":
        parent = model.dataset(eid)
        if sub:
            needed = set(parent["primary_key"])
            found[f"{kind}:{eid} (parent contract)"] = {
                k: v for k, v in parent.items() if k != "fields"} | {
                "fields": [f for f in parent["fields"] if f["name"] in needed]}
            if body.get("value_mapping"):
                visit(f"value_mapping:{body['value_mapping']}", 0)
        else:
            for rel, other in model.relationships_of(eid):
                visit(f"relationship:{rel['name']}", 0)
                visit(model.ref(other), 0)
        visit(f"domain:{parent['domain']}", 0)
    for dep in dependencies(model, kind, body if not sub else model.dataset(eid)):
        if not sub or dep.startswith("domain:"):
            visit(dep, 1 if kind == "relationship" else 0)
    return list(found.items())


def _plain(body: dict) -> dict:
    return {k: v for k, v in body.items() if k not in PROSE}


def _renderings(ref: str, body: dict, keep: set[str]) -> list[dict]:
    """One required definition at each of `LEVELS`: whole; without prose, with only the fields in `keep` (keys,
    join fields, fields the message or SQL names) and the other fields by name; names only; counts. The section
    title carries the ref, and one `SHORTENED` section says how to read the rest, so a hub with hundreds of
    dependencies costs a line each. A definition without fields keeps its identifying keys."""
    plain = _plain(body)
    fields = body.get("fields")
    if isinstance(fields, list):
        kept = [_plain(f) for f in fields if f.get("name") in keep]
        others = [f.get("name") for f in fields if f.get("name") not in keep]
        keys = {**plain, "fields": kept} | ({"other_fields": others} if others else {})
        names = {k: plain[k] for k in ("name", "label", "domain", "source", "primary_key") if k in plain} | {
            "fields": [f.get("name") for f in fields]}
        counts = {"field_count": len(fields)}
        return [body, keys, names, counts]
    names = {k: plain[k] for k in ("name", "label", "domain", "from", "to", "from_columns", "to_columns",
                                    "cardinality", "dataset", "field") if k in plain}
    for k, v in plain.items():
        if isinstance(v, list) and k not in names:
            names[f"{k}_count"] = len(v)
    counts = {k: plain[k] for k in ("from", "to") if k in plain}
    return [body, plain, names, counts]


def _named(*texts: str) -> set[str]:
    """Casefolded words of the message and the workbench SQL, to keep the fields they name."""
    return {w.casefold() for text in texts if isinstance(text, str) for w in re.findall(r"[A-Za-z_][\w]*", text)}


def grouped(hits: list[dict], model: Model, domain: str | None, shown: set[str], anchor: str | None) -> list[dict]:
    """Search hits as candidates, one an object and at most `CANDIDATES`, in the order the search ranked them.

    A dataset, its fields and the source table it reads are one object: told once, by the dataset's own card
    when the search found it and by the best hit otherwise, with the other hits named in `also_matched`. A long
    question otherwise spends its slots on several cards of the same few datasets. An object the prompt already
    holds (`shown`), or a part of one, is left out, as are the parts of the anchor."""
    bound: dict[str, str] = {}

    def owner(ref: str) -> str:
        kind, _, name = ref.partition(":")
        if kind == "dataset":
            return ref.split("/")[0]
        if kind == "technical":
            if name not in bound:
                ds = bound_dataset(model, name, domain)
                bound[name] = model.ref(ds["name"]) if ds else ref
            return bound[name]
        return ref

    groups: dict[str, dict] = {}
    for hit in hits:
        ref, of = hit["ref"], owner(hit["ref"])
        if ref in shown or of in shown or (anchor and ref.startswith(anchor + "/")):
            continue
        group = groups.get(of)
        if group is None:
            if len(groups) < CANDIDATES:
                groups[of] = {**hit, "also_matched": [], "object": of}
            continue
        if ref == of and group["ref"] != of:  # the dataset itself was found too: it tells the object better
            group["also_matched"].insert(0, group["label"])
            group.update(hit)
        elif hit["label"] not in group["also_matched"]:
            group["also_matched"].append(hit["label"])
    out = []
    for group in groups.values():
        group["also_matched"] = group["also_matched"][:ALSO_MATCHED]
        # `object` is told only where it is not the hit itself; `also_matched` only when there is one
        out.append({k: v for k, v in group.items() if not (k == "also_matched" and not v)
                    and not (k == "object" and v == group["ref"])})
    return out


def sql_in(text: str, dialect: str) -> tuple[str, list[str]] | None:
    """The query a message carries, with the tables it reads: a fenced block, or the text from the first line
    that starts with SELECT or WITH, when it parses as one SELECT that reads a table."""
    if not isinstance(text, str) or len(text) > SQL_CHARS:
        return None
    found = [m.group(1) for m in _FENCED.finditer(text)]
    if start := _STATEMENT.search(text):
        found.append(text[start.start():])
    for candidate in found:
        sql = candidate.strip().rstrip(";").strip()
        if sql and (tables := tables_named(sql, dialect)):
            return sql, tables
    return None


def named_query(messages: list[dict], workbench: dict | None, model: Model, domain: str | None) -> dict | None:
    """The query this turn is about, and what the catalog and the saved schema know of the tables it names.

    It is the workbench's SQL, or else the query in the latest of the last `SQL_TURNS` user messages that
    names a table with a dataset or in the saved schema: a sentence that happens to parse as SQL names neither.
    The first `NAMED_TABLES` tables are looked up by name, the dataset of each in the model and the others in
    the snapshot, in one read and without asking the source; the rest are listed in `more`."""
    try:
        source = active_source()
    except ValueError:
        return None  # no source this build reads: there is no dialect to read a query in
    source_dialect = source.dialect
    if workbench is not None:
        sql = workbench.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            return None
        try:
            dialect = dialect_name(workbench.get("dialect") or source_dialect)
        except ValueError:
            dialect = source_dialect
        candidates = [("workbench", sql, dialect, tables_named(sql, dialect))]
    else:
        said = [m["content"] for m in reversed(messages) if m["role"] == "user"][:SQL_TURNS]
        candidates = [("message", *found[:1], source_dialect, found[1]) for text in said
                      if (found := sql_in(text, source_dialect))]
    for origin, sql, dialect, tables in candidates:
        looked, more = tables[:NAMED_TABLES], tables[NAMED_TABLES:]
        datasets, unbound = {}, []
        for table in looked:
            ds = bound_dataset(model, table, domain)
            if ds:
                datasets[ds["name"]] = ds
            else:
                unbound.append(table)
        known: dict | None = {}
        if unbound:
            try:
                known = source.known(set(unbound), wait_s=SCHEMA_WAIT_S)
            except (SourceNotReady, SourceTimeout, SQLAlchemyError, OSError, ValueError):
                known = None  # the schema is not read yet or cannot be: the datasets are still told
        if origin == "message" and not datasets and not known:
            continue
        found = known or {}
        return {"sql": sql, "dialect": dialect, "from": origin, "tables": tables,
                "datasets": list(datasets.values()),
                "without_dataset": [found[t.casefold()] for t in unbound if t.casefold() in found],
                "unknown": [] if known is None else [t for t in unbound if t.casefold() not in found],
                "more": more + (unbound if known is None else [])}
    return None


def build(selection: dict | None, cs_id: str | None, model: Model, user: dict, *,
          system: str, tools: tuple[ToolSpec, ...], accountant: TokenAccountant, messages: list[dict] | None = None,
          workbench: dict | None = None, earlier_turns: int | None = None) -> dict:
    """The system context and the conversation for one assistant turn, within the model's input capacity.

    `messages` is the conversation, the new message last. Its earlier turns are shown within the assistant's
    history budget (`conversation.window`): the latest whole, a few before them as excerpts. `earlier_turns`
    is how many earlier turns the conversation has when `messages` holds only the latest of them."""
    messages = messages or []
    for message in messages:
        if message.get("role") not in ("user", "assistant") or not isinstance(message.get("content"), str):
            raise ValueError("Conversation messages must have a user or assistant role and text content")
    messages = [{"role": m["role"], "content": m["content"]} for m in messages]
    latest = messages[-1:] or [{"role": "user", "content": "Explain the current selection."}]
    query = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    budget = accountant.limits.capacity(accountant.profile, tools=bool(tools))
    soft = int(budget * accountant.limits.soft_ratio)
    sections: list[dict] = []

    def text(content) -> str:
        return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, separators=(",", ":"))

    def add(priority: int, title: str, content, required: bool = False, *, part: str | None = None,
            renderings: list | None = None, level: int = 0):
        section = {"priority": priority, "title": title, "text": f"## {title}\n{text(content)}", "required": required}
        if renderings:  # a required definition that may shrink: `part` says which group it shrinks with
            told = [f"## {title}\n{text(r)}" for r in renderings]
            section |= {"part": part, "level": level, "renderings": told, "text": told[level]}
        sections.append(section)

    add(1, "Current user", user, True)
    ref = _selection_ref(selection)
    if ref and ref.startswith("correction:"):
        correction = store.get_correction(selection["id"])
        if correction:
            add(2, "Reported issue", {k: correction[k] for k in (
                "id", "question", "category", "observed", "expected", "element", "step_index", "trace")}, True)
            ref = correction.get("element")
    selected = refs.body_of(model, ref) if ref else None
    domain = (selected or {}).get("domain") or (selection or {}).get("domain") or model.default_domain()
    if workbench is not None:
        add(2, "Query workbench", {"domain": domain, **workbench}, True)
    if not domain:
        add(2, "Empty catalog", "There is no domain. Help the user name a business area and propose its domain first.", True)
    elif not model.datasets(domain):
        add(2, "Empty catalog", f"Domain {domain} has no datasets yet. Start with tables used in trusted SQL.", True)
    published = store.published_model()
    certs = store.certification_status(published)
    # Fields a shortened definition keeps whole: keys, fields joining the selection to what it needs, and fields
    # the person's message or the workbench SQL names.
    named = _named(query, (workbench or {}).get("sql", ""))
    needed = _dependencies(model, ref) if selected else []
    if selected:  # the selection's own domain is where its query's tables are looked for
        kind, eid, _, _ = refs.parse(ref)
        if kind == "domain":
            domain = eid
        elif (owner := model.get(kind, eid)) and owner.get("domain"):
            domain = owner["domain"]
    # What the turn's query names is looked up, not ranked: a search of a long query's words can leave out a
    # table the query reads, and the person named it.
    asked = named_query(messages or latest, workbench, model, domain)
    named |= _named(asked["sql"]) if asked else set()
    between: dict[str, dict] = {}
    if asked:
        names = [ds["name"] for ds in asked["datasets"]]
        for i, one in enumerate(names):
            for other in names[i + 1:]:
                between.update({rel["name"]: rel for rel in model.relationships_between(one, other)})
        between = dict(list(between.items())[:NAMED_RELATIONSHIPS])

    def keep(name: str, body: dict) -> set[str]:
        fields = {f["name"] for f in body.get("fields") or [] if isinstance(f, dict) and "name" in f}
        out = set(body.get("primary_key") or []) | {f for key in body.get("unique_keys") or [] for f in key}
        out |= {f["name"] for f in body.get("fields") or [] if isinstance(f, dict) and "name" in f
                and (f["name"].casefold() in named or (field_column(f) or "").casefold() in named)}
        for _, rel in [(ref, selected)] + needed + list(between.items()):
            if isinstance(rel, dict) and "from_columns" in rel:
                out |= set(rel["from_columns"]) if rel.get("from") == name else set()
                out |= set(rel["to_columns"]) if rel.get("to") == name else set()
        return out & fields

    if selected:
        certification = certs.get(ref, {"state": "uncertified"})
        if refs.body_of(published, ref) != selected:
            certification = {"state": "draft", "published": certification}
        add(2, f"Current selection ({ref})", {"definition": selected, "certification": certification}, True,
            part="selection", renderings=[{"definition": r, "certification": certification}
                                          for r in _renderings(ref, selected, keep(eid, selected))])
    elif ref:
        add(2, "Current selection", {"ref": ref, "note": "No definition exists in this model"}, True)
    shown = {ref} if selected else set()  # Definitions already in the prompt are not repeated as candidates.
    if selected:
        for dep_ref, body in needed:
            add(4, f"Required dependency {dep_ref}", body, True, part="dependencies",
                renderings=_renderings(dep_ref, body, keep(refs.parse(dep_ref.split(" ")[0])[1], body)))
            shown.add(dep_ref.split(" ")[0])
        for decision in store.list_decisions(ref, limit=20):
            add(5, f"Decision log (memory) {decision['id']}", {k: decision[k] for k in (
                "element", "type", "text", "author", "element_changed")})
    if asked:
        for ds in asked["datasets"]:
            ds_ref = model.ref(ds["name"])
            if ds_ref in shown:
                continue
            # A wide dataset starts with its key, its join fields and the fields the query names; get_element
            # has the rest. It still shrinks with the dependencies when the required context does not fit.
            told = _renderings(ds_ref, ds, keep(ds["name"], ds))
            add(4, f"Named in your SQL {ds_ref}", ds, True, part="dependencies", renderings=told,
                level=int(len(text(ds)) > NAMED_WHOLE_CHARS))
            shown.add(ds_ref)
        for name, rel in between.items():
            rel_ref = f"relationship:{name}"
            if rel_ref not in shown:
                add(4, f"Named in your SQL {rel_ref}", rel, True, part="dependencies",
                    renderings=_renderings(rel_ref, rel, set()))
                shown.add(rel_ref)
        rest = {"without_dataset": [{"table": t["name"], "columns": len(t["columns"]),
                                     "key": [c["name"] for c in t["columns"] if c.get("pk")]}
                                    for t in asked["without_dataset"]],
                "not_in_the_saved_schema": asked["unknown"], "not_looked_up": asked["more"]}
        if any(rest.values()):
            add(4, "Other tables in your SQL", {k: v for k, v in rest.items() if v})
    instructions = ((model.get("domain", domain or "") or {}).get("ai_context") or {}).get("instructions")
    if instructions:
        add(6, f"Domain instructions ({domain})", instructions)
    # Candidates come from the person's words and from the object they are working on: definitions like the
    # selection rank higher even when the message does not name them. Without a message the selection's label
    # is the query.
    anchor = ref if selected else None
    search_text = query or (selected or {}).get("label") or ""
    retrieved = retrieval.search(model, search_text, domain=domain, anchor=anchor, limit=30) \
        if search_text else {"hits": [], "mode": "lexical", "warnings": []}
    found = len(retrieved["hits"])
    retrieved["hits"] = grouped(retrieved["hits"], model, domain, shown, anchor)
    for hit in retrieved["hits"]:
        add(7, f"Catalog candidate {hit['ref']}", hit)
    if cs_id:
        # A large change set is not read into every turn: the proposals about what this turn concerns (what the
        # prompt holds and what the search found) are told in full and the others are counted, by status and by
        # element. A turn that concerns nothing in particular is about the change set, and gets its newest.
        concerned = [tuple(refs.parse(r)[:2]) for r in [*shown, *(h.get("object", h["ref"]) for h in retrieved["hits"])]
                     if not r.startswith("technical:")]
        about = store.proposals_about(cs_id, concerned or None, PROPOSALS)
        for proposal in about["items"]:
            add(3, proposal_title(proposal["id"]), {k: proposal[k] for k in (
                "summary", "status", "refs", "needs_confirmation_by", "evidence")})
        counts = store.proposal_counts(cs_id)
        if counts["total"] > len(about["items"]):
            told: dict[str, int] = {}
            for proposal in about["items"]:
                of = store.element_ref(proposal["kind"], proposal["element_id"])
                told[of] = told.get(of, 0) + 1
            # `by_status` counts the whole change set; `not_shown_by_element` the elements with the most left.
            left = [{"ref": e["ref"], "proposals": e["proposals"] - told.get(e["ref"], 0)} for e in counts["elements"]]
            add(3, "Proposals of the change set not shown here", {
                "proposals": counts["total"], "shown": len(about["items"]), "by_status": counts["by_status"],
                "not_shown_by_element": [e for e in left if e["proposals"] > 0],
                "read": "get_element returns an element's draft definition and the proposals about it."})
    for question in store.list_questions(status="open"):
        about_ref = question["about"]
        if (cs_id and question["change_set_id"] == cs_id) or (
                ref and (about_ref == ref or about_ref.startswith(ref + "/"))):
            add(3, f"Open question {question['id']}", {k: question[k] for k in (
                "about", "text", "ask_role", "blocking", "options")})
    add(7, "Catalog overview", [{"name": d["name"], "label": d["label"], "row_meaning": d["row_meaning"]}
                                for d in model.datasets(domain)])
    sections.sort(key=lambda section: section["priority"])

    def prompt(items):
        context = "\n\n".join(s["text"] for s in items)
        return {"role": "system", "content": system + "\n\n" + context}

    def estimate(items, history, *, native=False):
        turns = [prompt(items), *history]
        request = ChatRequest(tuple(Message.from_text(m["role"], m["content"]) for m in turns), tools)
        return accountant.estimate(request, native=native)

    required = [s for s in sections if s["required"]]

    def explain_shortening():  # say once, ahead of the first shortened definition, how to read them
        if any(s["title"] == "Shortened definitions" for s in required):
            return
        note = {"priority": 4, "title": "Shortened definitions", "text": SHORTENED, "required": True}
        first = min(i for i, s in enumerate(required) if s.get("part"))
        note["priority"] = required[first]["priority"]
        required.insert(first, note)
        sections.insert(sections.index(required[first + 1]), note)

    if any(s.get("level") for s in required):
        explain_shortening()
    minimum = estimate(required, latest)
    omitted, events = [], []
    # Required definitions too large for the budget shrink, dependencies before the selection, one level at a time
    # for the whole group; the workbench, the user and a reported issue stay whole. Only the smallest rendering
    # that still does not fit blocks the turn.
    for part in ("dependencies", "selection"):
        group = [s for s in required if s.get("part") == part]
        for level in range(1, len(LEVELS)):
            if minimum.tokens <= budget or not group:
                break
            explain_shortening()
            for s in group:
                if s["level"] < level:
                    s["level"], s["text"] = level, s["renderings"][level]
            before, minimum = minimum.tokens, estimate(required, latest)
            events.append({"tier": "required_context", "reason": f"{part}_{LEVELS[level]}", "before": before,
                           "after": minimum.tokens})
    if minimum.tokens > budget and getattr(accountant.model, "native_count", False):
        # Check an optional native counter only for a real admission decision.
        request = ChatRequest(tuple(Message.from_text(m["role"], m["content"]) for m in [prompt(required), *latest]), tools)
        if accountant.request_bytes(request) <= accountant.limits.max_request_bytes:
            minimum = estimate(required, latest, native=True)
    blocked = minimum.tokens > budget
    history = list(latest)
    earlier = conversation.units_of(messages[:-1])
    earlier_total = max(earlier_turns or 0, len(earlier))
    whole = shortened = excerpted = 0
    summary = None
    if earlier and not blocked:
        # The local counter fits the turns to the history budget; the whole request is then checked as it is sent.
        shown = conversation.window(earlier, conversation.policy("assistant"), accountant.text_tokens,
                                    room=budget - minimum.tokens, total=earlier_total)
        recent = [entry for entry in shown.shown if entry.form != "excerpt"]
        for entry in reversed(recent):
            candidate = [{"role": role, "content": content} for role, content in
                         (("user", entry.question), ("assistant", entry.answer)) if content] + history
            before = estimate(required, candidate).tokens
            if before > budget:
                events.append({"tier": "history", "reason": "hard", "before": before,
                               "after": estimate(required, history).tokens})
                break
            history = candidate
            whole += 1
            shortened += entry.form == "shortened"
        excerpts = [{"role": role, "excerpt": content} for entry in shown.shown if entry.form == "excerpt"
                    for role, content in (("user", entry.question), ("assistant", entry.answer)) if content]
        if excerpts and whole == len(recent):
            summary = {"role": "assistant", "content": "Earlier conversation excerpts (abbreviated; may omit details):\n"
                       + json.dumps(excerpts, ensure_ascii=False)}
            if estimate(required, [summary, *history]).tokens <= soft:
                history.insert(0, summary)
                excerpted = sum(entry.form == "excerpt" for entry in shown.shown)
            else:
                summary = None
    left_out = earlier_total - whole - excerpted
    if left_out:
        omitted.append(f"Conversation history ({left_out} older turns)")
    selected_sections = list(required)
    for section in sections:
        if section["required"]:
            continue
        candidate = sorted(selected_sections + [section], key=lambda s: s["priority"])
        if not blocked and estimate(candidate, history).tokens <= soft:
            selected_sections = candidate
        else:
            omitted.append(section["title"])
    used = estimate(selected_sections, history)
    if len(selected_sections) < len(sections) and not blocked:
        events.append({"tier": "optional_context", "reason": "soft", "before": estimate(sections, history).tokens,
                       "after": used.tokens})
    kept = {id(s) for s in selected_sections}
    return {"system": system, "context": "\n\n".join(s["text"] for s in selected_sections),
            "sections": [s["title"] for s in selected_sections], "messages": history,
            # Every section considered, for the run's record: how large it was and whether it went in.
            "parts": [{"title": s["title"], "chars": len(s["text"]), "required": s["required"], "kept": id(s) in kept}
                      | ({"rendering": LEVELS[s["level"]]} if s.get("level") else {}) for s in sections],
            "required_context": "\n\n".join(s["text"] for s in required),
            "required_sections": [s["title"] for s in required],
            "retrieval": {"mode": retrieved["mode"], "refs": [h["ref"] for h in retrieved["hits"]],
                          "warnings": retrieved["warnings"], "hits": found},
            # The query the turn is about, when it has one, and the tables it names.
            "query": {k: asked[k] for k in ("sql", "dialect", "from", "tables")} if asked else None,
            "budget": {"version": 2, "limit": budget, "soft_limit": soft, "used": used.tokens,
                       "estimator": used.raw.method, "blocked": blocked, "required": minimum.tokens,
                       "output_reserve": accountant.limits.output_reserve(accountant.profile),
                       "tool_reserve": accountant.limits.tool_reserve if tools else 0, "compactions": events,
                       "omitted": omitted, "history_summarized": bool(summary),
                       # Earlier turns of the conversation: shown whole or cut to the turn budget, shown as
                       # excerpts, and not shown.
                       "history": {"turns": whole, "shortened": shortened, "excerpts": excerpted, "omitted": left_out}}}
