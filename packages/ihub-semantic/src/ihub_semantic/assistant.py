"""Modeling assistant: scoped context assembly, tools, an LLM tool loop, and a deterministic offline fallback.

The assistant only ever creates proposals (in the active change set) and questions (in an owner's inbox).
It cannot accept, certify, or publish.
"""

from __future__ import annotations

import json
import re

from ihub_core import ChatModel, ChatRequest, Message, ProviderError, ToolSpec

from . import ai, assistant_context, refs, rename, retrieval, store, technical
from .compiler import Plan, PlanError
from .db import QueryRejected
from .describe import describe_relationship, USE_SHORT
from .diff import get_at, parse_dotted, set_at
from .extract import extract, humanize
from .model import Model
from .runtime import ask, execute_plan, expected_operations

SYSTEM_PROMPT = """You help business owners and developers maintain a semantic catalog.
You produce proposals and questions, never final decisions.

Rules:
- Use only datasets, fields, and values that exist in the catalog or in tool results.
  Never invent table names, columns, codes, or business definitions.
- Grain, identity, relationship use, expected cardinality, and business definitions require confirmation
  by the owning role. Propose them with evidence and set needs_confirmation_by.
- When a decision belongs to a business owner and the current user is not one, use ask_owner instead of guessing.
- Prefer existing definitions. Before proposing a new element, search for one that already means the same thing.
- Every proposal cites evidence: a tool result, a SQL span, a recorded decision, or the user's statement.
- Complex logic goes in reviewed SQL attached to an element, not in new syntax.
- Respect recorded decisions and rejections; if you think one should be revisited, say so and explain why.
- Relationship uses: qualify = keep rows that have a match (EXISTS); exclude = NOT EXISTS;
  enrich = add columns from at most one related row; expand = one row per related match.
When authoring from trusted SQL, follow this order:
1. Identify the domain. If it is missing, ask its name and propose a domain with an id and label.
2. Extract the query and propose draft datasets for its source tables.
3. Confirm what one row means and which fields identify it.
4. Reconcile coded values with the domain's value sets.
5. Review relationships, match conditions and their effects on row counts.
6. Save the SQL and its question as a reference query in the active domain.
7. Verify the modeled answer against the trusted query.
Use the current Query workbench section when the user refers to their SQL or a finding.
Answer concisely in plain business language. Mention which proposals or questions you created."""


# ---------------------------------------------------------------- context assembly

def build_context(selection: dict | None, cs_id: str | None, model: Model, user: dict,
                  messages: list[dict] | None = None, workbench: dict | None = None) -> dict:
    return assistant_context.build(selection, cs_id, model, user, system=SYSTEM_PROMPT,
                                   tools=TOOL_SPECS, messages=messages, workbench=workbench)


# ---------------------------------------------------------------- tools

TOOL_SPECS = tuple(ToolSpec(**spec) for spec in [
    {"name": "search_catalog", "description": "Search datasets, fields, value sets and source tables.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"},
         "domain": {"type": "string"}, "kinds": {"type": "array", "items": {"type": "string"}}},
                    "required": ["query"]}},
    {"name": "get_element", "description": "Get a catalog element definition (draft state).",
     "parameters": {"type": "object", "properties": {"kind": {"type": "string"}, "id": {"type": "string"},
         "ref": {"type": "string", "description": "Stable reference, e.g. dataset:licenses/fields/status"}}}},
    {"name": "sample_values", "description": "Read up to 50 distinct values of a known column or field.",
     "parameters": {"type": "object", "properties": {"table": {"type": "string"}, "dataset": {"type": "string"},
         "column": {"type": "string"}, "n": {"type": "integer", "minimum": 1, "maximum": 50}}, "required": ["column"]}},
    {"name": "profile_column", "description": "Profile a column of a source table or a field of a dataset.",
     "parameters": {"type": "object", "properties": {"table": {"type": "string"}, "dataset": {"type": "string"},
                                                     "column": {"type": "string"}}, "required": ["column"]}},
    {"name": "check_cardinality", "description": "Measure match rate and cardinality between two datasets.",
     "parameters": {"type": "object", "properties": {
         "dataset": {"type": "string"}, "target": {"type": "string"},
         "match": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}},
         "required": ["dataset", "target", "match"]}},
    {"name": "parse_reference_query", "description": "Extract proposals from a SQL query.",
     "parameters": {"type": "object", "properties": {"sql": {"type": "string"}, "dialect": {"type": "string"},
                                                     "question": {"type": "string"}}, "required": ["sql"]}},
    {"name": "run_question", "description": "Answer a business question against the draft model.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
    {"name": "propose_change",
     "description": "Create a proposal in the active change set. edits: list of {op: set|add_item|remove_item|create|"
                    "delete, path: dotted path like 'relationships.covers_product_line.uses', value}.",
     "parameters": {"type": "object", "properties": {
         "kind": {"type": "string"}, "element_id": {"type": "string"},
         "edits": {"type": "array", "items": {"type": "object"}}, "summary": {"type": "string"},
         "evidence": {"type": "array", "items": {"type": "string"}},
         "needs_confirmation_by": {"type": "string", "enum": ["business_owner", "developer", "reviewer"]}},
         "required": ["kind", "element_id", "edits", "evidence", "needs_confirmation_by"]}},
    {"name": "ask_owner", "description": "Route a question to a role's inbox instead of guessing.",
     "parameters": {"type": "object", "properties": {
         "about": {"type": "string", "description": "element ref like dataset:licenses/fields/status"},
         "text": {"type": "string"}, "ask_role": {"type": "string", "enum": ["business_owner", "developer", "reviewer"]},
         "options": {"type": "array", "items": {"type": "string"}}, "blocking": {"type": "boolean"},
         "action": {"type": "object", "description":
                    'What the answer becomes: {"path": "row_meaning"} sets that attribute of the element the '
                    'question is about; {"type": "value_set"} turns "CODE = Name" pairs into a value set.'}},
         "required": ["about", "text", "ask_role"]}},
    {"name": "get_memory", "description": "Decision log, rejections and answers recorded for an element.",
     "parameters": {"type": "object", "properties": {"element": {"type": "string"}}, "required": ["element"]}},
])


class Ctx:
    def __init__(self, cs_id: str | None, user: dict, workbench: dict | None = None):
        self.cs_id, self.user = cs_id, user
        self.workbench = workbench
        self.domain: str | None = None
        self.proposals: list[str] = []
        self.questions: list[str] = []
        self.log: list[dict] = []

    def model(self) -> Model:
        return store.get_model(self.cs_id)

    def ensure_cs(self, title: str) -> str:
        if not self.cs_id:
            self.cs_id = store.create_change_set(title, self.user["name"])["id"]
        return self.cs_id


def apply_edits(doc: dict | None, edits: list[dict]) -> dict | None:
    for e in edits:
        op = e.get("op", "set")
        if op == "create":
            doc = e["value"]
        elif op == "delete":
            return None
        elif op == "set":
            doc = set_at(doc, parse_dotted(doc, e["path"]), e.get("value"))
        elif op == "add_item":
            path = parse_dotted(doc, e["path"])
            items = list(get_at(doc, path) or []) + [e["value"]]
            doc = set_at(doc, path, items)
        elif op == "remove_item":
            doc = set_at(doc, parse_dotted(doc, e["path"]), None)
    return doc


def run_tool(name: str, args: dict, ctx: Ctx) -> dict:
    m = ctx.model()
    try:
        if name == "search_catalog":
            return retrieval.search(m, args["query"], domain=args.get("domain") or ctx.domain,
                                    kinds=args.get("kinds"), limit=20)
        if name == "get_element":
            ref = args.get("ref") or refs.make(args["kind"], args["id"])
            element = refs.body_of(m, ref)
            published = store.published_model()
            certification = store.certification_status(published).get(ref)
            if element != refs.body_of(published, ref):
                certification = {"state": "draft", "published": certification}
            return {"element": element, "certification": certification, "dependents": rename.references(m, ref)}
        if name == "sample_values":
            ds = m.dataset(args["dataset"]) if args.get("dataset") else None
            return technical.sample_values(args["column"], table=args.get("table"), dataset=ds, n=args.get("n", 10))
        if name == "profile_column":
            ds = m.dataset(args["dataset"]) if args.get("dataset") else None
            return technical.profile(args["column"], table=args.get("table"), dataset=ds)
        if name == "check_cardinality":
            return technical.dataset_match_stats(m, args["dataset"], args["target"], [tuple(p) for p in args["match"]])
        if name == "parse_reference_query":
            res = extract(args["sql"], m, args.get("dialect", "sqlite"), args.get("question", ""))
            return {"errors": res["errors"], "findings": [
                {"title": f["title"], "severity": f["severity"], "conflict": f["conflict"],
                 "options": [o["label"] for o in f["options"]]} for f in res["findings"]]}
        if name == "run_question":
            res = ask(args["question"], m)
            return {k: res.get(k) for k in ("error", "notes", "steps", "grain", "row_count")} | {
                "rows": (res.get("rows") or [])[:5]}
        if name == "propose_change":
            if not args.get("evidence") or not all(isinstance(e, str) and e.strip() for e in args["evidence"]):
                raise ValueError("Every proposal must cite evidence")
            if args.get("needs_confirmation_by") not in store.ROLES:
                raise ValueError("Every assistant proposal must name the role that confirms it")
            cs = ctx.ensure_cs("Assistant proposals")
            current = m.get(args["kind"], args["element_id"])
            after = apply_edits(current, args["edits"])
            p = store.add_proposal(cs, args["kind"], args["element_id"], after=after, channel="assistant",
                                   author=f"assistant (for {ctx.user['name']})", summary=args.get("summary"),
                                   evidence=args.get("evidence"), needs_confirmation_by=args.get("needs_confirmation_by"))
            if p:
                ctx.proposals.append(p["id"])
                return {"proposal": p["id"], "summary": p["summary"]}
            return {"proposal": None, "note": "No change compared with the draft"}
        if name == "ask_owner":
            qn = store.create_question(args["about"], f"assistant (for {ctx.user['name']})", args["ask_role"],
                                       args["text"], args.get("options"), blocking=args.get("blocking", False),
                                       change_set_id=ctx.cs_id, action=args.get("action"))
            ctx.questions.append(qn["id"])
            return {"question": qn["id"]}
        if name == "get_memory":
            return {"decisions": store.list_decisions(args["element"], limit=20)}
        return {"error": f"Unknown tool {name}"}
    except (QueryRejected, PlanError, ValueError, KeyError, store.ConflictError) as e:
        return {"error": str(e)}


# ---------------------------------------------------------------- entry point

def chat(messages: list[dict], selection: dict | None, cs_id: str | None, user: dict, mode: str = "chat",
         workbench: dict | None = None) -> dict:
    if user["role"] not in store.ROLES:
        raise store.PermissionDenied("The modeling assistant is available to editors")
    if mode not in ("chat", "explain", "interview", "fix"):
        raise ValueError("Unknown assistant mode")
    text = messages[-1].get("content", "") if messages else ""
    if mode == "chat" and isinstance(text, str):
        if re.match(r"\s*(explain|why)\b", text, re.I):
            mode = "explain"
        elif re.search(r"\b(interview|model this|onboard)\b", text, re.I):
            mode = "interview"
    ctx = Ctx(cs_id, user, workbench)
    model = ctx.model()
    selected = model.get((selection or {}).get("kind", ""), (selection or {}).get("id", ""))
    ctx.domain = (selected or {}).get("domain") or (selection or {}).get("domain") or model.default_domain()
    if selected and (selection or {}).get("kind") == "domain":
        ctx.domain = selected["id"]
    built = build_context(selection, cs_id, model, user, messages, workbench)
    chat_model = ai.current().chat
    use_tools = chat_model is not None and chat_model.capabilities.tools
    if mode == "fix" and selection and selection.get("kind") == "correction":
        use_tools = False
        reply = draft_fix(selection["id"], ctx)
    elif use_tools:
        try:
            reply = _llm_loop(chat_model, built, ctx, mode)
        except ProviderError:
            reply = "The model provider could not complete this turn. Any proposals already created are available for review."
    else:
        reply = _fallback(mode if mode in ("explain", "interview") else text, selection, ctx, model)
    run_id = store.record_assistant_run(cs_id=ctx.cs_id, author=user["name"], domain=ctx.domain, mode=mode,
        selection=selection, model=chat_model.model_id if use_tools else "offline",
        prompt_digest=refs.digest(SYSTEM_PROMPT), proposals=ctx.proposals, questions=ctx.questions, budget=built["budget"])
    return {"run_id": run_id, "reply": reply, "proposals": [store.get_proposal(p) for p in ctx.proposals],
            "questions": [store.get_question(q) for q in ctx.questions], "tool_log": ctx.log,
            "change_set_id": ctx.cs_id, "context_sections": built["sections"],
            "context_budget": built["budget"], "retrieval": built["retrieval"], "llm": use_tools}


def _llm_loop(chat_model: ChatModel, built: dict, ctx: Ctx, mode: str = "chat") -> str:
    if built["budget"]["blocked"]:
        return ("Required context exceeds the assistant's context budget. Shorten the workbench SQL or message, "
                "select a field or relationship, or increase "
                "ASSISTANT_INPUT_TOKEN_BUDGET. No proposals were created.")
    convo = [Message.from_text("system", built["system"] + "\n\n" + built["context"])]
    convo.extend(Message.from_text(m["role"], m["content"]) for m in built["messages"])
    for _ in range(8):
        used = assistant_context.request_cost(convo, TOOL_SPECS)
        if used > built["budget"]["limit"]:
            return "Reached the assistant context budget. Review any proposals already created, then narrow the request."
        built["budget"]["used"] = used
        message = chat_model.complete(ChatRequest(tuple(convo), tools=TOOL_SPECS)).message
        if not message.tool_calls:
            return message.text
        convo.append(message)
        for call in message.tool_calls:
            if len(ctx.log) >= 24:
                return "Stopped after 24 tool calls. Review the proposals already created before continuing."
            name = call.name
            try:
                args = call.parse_arguments()
                if mode == "explain" and name in ("propose_change", "ask_owner"):
                    result = {"error": "Explain mode is read-only"}
                else:
                    result = run_tool(name, args, ctx)
            except (ValueError, TypeError) as error:
                args, result = {}, {"error": str(error)}
            ctx.log.append({"tool": name, "args": args, "result": result})
            payload = json.dumps(result, default=str)
            if assistant_context.token_cost(payload) > 6000:
                payload = json.dumps({"truncated": True, "note": "Result is too large; use a more specific request.",
                                      "available_keys": list(result)})
            convo.append(Message.from_text("tool", payload, tool_call_id=call.id))
    return "Stopped after too many tool calls."


# ---------------------------------------------------------------- deterministic fallback

HELP = """The offline assistant supports these commands about the selected dataset:
- "interview" — walk the onboarding checklist (row meaning, identity, code values, relationships, defaults)
- "describe fields" — draft missing field descriptions from profiling
- "suggest relationships" — find matching keys to other datasets and measure them
- "explain" — explain the selected dataset/relationship and its recorded decisions
- "profile <field>" — profile a field
On the Issues page, "Draft fix" asks me to triage a reported answer and propose a correction."""


def _tool(ctx: Ctx, name: str, args: dict) -> dict:
    res = run_tool(name, args, ctx)
    ctx.log.append({"tool": name, "args": args, "result": res})
    return res


def _fallback(text: str, selection: dict | None, ctx: Ctx, model: Model) -> str:
    t = text.lower()
    ds = model.dataset(selection["id"]) if selection and selection.get("kind") == "dataset" else None
    if not ds:
        return HELP + "\n\nSelect a dataset (Datasets page or Model view) to work on it."
    if "interview" in t or "model this" in t or "onboard" in t:
        return _interview(ds, ctx, model)
    if "describ" in t:
        return _describe_fields(ds, ctx)
    if "explain" in t or "why" in t:
        return _explain(ds, selection, model)
    if "relationship" in t or "relate" in t:
        return _suggest_relationships(ds, ctx, model)
    if m := re.search(r"profile\s+(\w+)", t):
        f = next((f for f in ds["fields"] if f["id"] == m.group(1) or f["label"].lower() == m.group(1)), None)
        if not f:
            return f"No field {m.group(1)} in {ds['label']}."
        p = _tool(ctx, "profile_column", {"dataset": ds["id"], "column": f["id"]})
        if "error" in p:
            return p["error"]
        top = ", ".join(f"{x['value']} ({x['count']})" for x in p["top_values"][:10])
        return f"{f['label']}: {p['rows']} rows, {p['nulls']} empty, {p['distinct']} distinct. Top values: {top}"
    return HELP


def _interview(ds: dict, ctx: Ctx, model: Model) -> str:
    lines = [f"Onboarding checklist for **{ds['label']}**:"]
    ref = f"dataset:{ds['id']}"
    open_qs = {q["about"]: q for q in store.list_questions(status="open", about_prefix=ref)}
    # 1. row meaning
    if not ds["row_meaning"]:
        if ctx.user["role"] == "business_owner":
            lines.append("1. Row meaning — not set. What does one row represent? Type it on the Overview tab.")
        elif ref not in open_qs:
            _tool(ctx, "ask_owner", {"about": ref, "ask_role": "business_owner", "blocking": True,
                                     "action": {"path": "row_meaning"},
                                     "text": f"What does one row of {ds['label']} represent?"})
            lines.append("1. Row meaning — not set; asked the business owner.")
        else:
            lines.append("1. Row meaning — waiting for the business owner.")
    else:
        lines.append(f"1. Row meaning — ✓ {ds['row_meaning']}")
    # 2. identity
    if not ds["identity"] and ds["source"].get("table"):
        candidates = []
        for f in ds["fields"][:12]:
            p = _tool(ctx, "profile_column", {"dataset": ds["id"], "column": f["id"]})
            if "error" not in p and p["rows"] and p["distinct"] == p["rows"] and not p["nulls"]:
                candidates.append(f["id"])
        if candidates:
            _tool(ctx, "propose_change", {"kind": "dataset", "element_id": ds["id"],
                                          "edits": [{"op": "set", "path": "identity", "value": [candidates[0]]}],
                                          "evidence": [f"{candidates[0]} is unique and never empty in current data"],
                                          "needs_confirmation_by": "reviewer"})
            lines.append(f"2. Identity — proposed {candidates[0]} (unique and non-empty in the data; needs review).")
        else:
            lines.append("2. Identity — no single unique column found; the developer should define a composite key.")
    else:
        lines.append(f"2. Identity — ✓ {', '.join(ds['identity']) or '(n/a)'}")
    # 3. code-like columns without value sets
    asked = 0
    for f in ds["fields"]:
        if f.get("values") or f.get("calculated"):
            continue
        p = _tool(ctx, "profile_column", {"dataset": ds["id"], "column": f["id"]})
        if "error" in p or not (1 < p["distinct"] <= 12):
            continue
        if all(len(str(x["value"])) <= 12 for x in p["top_values"]):
            about = f"{ref}/fields/{f['id']}"
            if about not in open_qs:
                vals = [str(x["value"]) for x in p["top_values"]]
                _tool(ctx, "ask_owner", {"about": about, "ask_role": "business_owner", "options": vals,
                                         "action": {"type": "value_set"},
                                         "text": f"What do the {f['label']} values {', '.join(vals)} mean in business "
                                                 f"terms? Answer like “{vals[0]} = name, {vals[-1]} = name”."})
                asked += 1
    lines.append(f"3. Code values — asked the business owner about {asked} field(s)." if asked else
                 "3. Code values — ✓ nothing new to ask.")
    # 4. relationships
    if not ds["relationships"]:
        lines.append("4. Relationships — " + _suggest_relationships(ds, ctx, model, brief=True))
    else:
        lines.append(f"4. Relationships — ✓ {len(ds['relationships'])} defined.")
    # 5. defaults
    if not ds["settings"]["default_columns"]:
        cols = [f["id"] for f in ds["fields"][:5]]
        _tool(ctx, "propose_change", {"kind": "dataset", "element_id": ds["id"],
                                      "edits": [{"op": "set", "path": "settings.default_columns", "value": cols}],
                                      "evidence": ["First five fields as a starting point"],
                                      "needs_confirmation_by": "business_owner"})
        lines.append("5. Default columns — proposed the first five fields.")
    else:
        lines.append("5. Default columns — ✓")
    lines.append("6. Example questions — add two or three real questions in the Verify page and save the good "
                 "answers as verified examples.")
    return "\n".join(lines)


def _describe_fields(ds: dict, ctx: Ctx) -> str:
    edits, notes = [], []
    for f in ds["fields"]:
        if f["description"]:
            continue
        p = _tool(ctx, "profile_column", {"dataset": ds["id"], "column": f["id"]})
        if "error" in p:
            continue
        if p["distinct"] == p["rows"]:
            desc = f"Identifier ({p['rows']} distinct values)."
        elif p["distinct"] <= 12:
            desc = "Code: " + ", ".join(str(x["value"]) for x in p["top_values"]) + "."
        else:
            desc = f"{humanize(f.get('source') or f['id'])} ({p['distinct']} distinct values)."
        if p["nulls"]:
            desc += f" Empty in {p['nulls']} of {p['rows']} rows."
        edits.append({"op": "set", "path": f"fields.{f['id']}.description", "value": desc})
        notes.append(f"- {f['label']}: {desc}")
    if not edits:
        return "Every field already has a description."
    _tool(ctx, "propose_change", {"kind": "dataset", "element_id": ds["id"], "edits": edits,
                                  "summary": f"Draft descriptions for {len(edits)} field(s) of {ds['label']}",
                                  "evidence": ["Column profiling"], "needs_confirmation_by": "business_owner"})
    return "Drafted descriptions from profiling (business owner should confirm):\n" + "\n".join(notes)


def _suggest_relationships(ds: dict, ctx: Ctx, model: Model, brief: bool = False) -> str:
    found = []
    for other in model.datasets(ds["domain"]):
        if other["id"] == ds["id"] or model.relationships_between(ds["id"], other["id"]):
            continue
        for f in ds["fields"]:
            if not f.get("source"):
                continue
            g = next((g for g in other["fields"] if g.get("source") and
                      (g["source"].lower() == f["source"].lower() or g["id"] == f["id"])), None)
            if not g:
                continue
            stats = _tool(ctx, "check_cardinality", {"dataset": ds["id"], "target": other["id"],
                                                     "match": [[f["id"], g["id"]]]})
            if "error" in stats or stats["unmatched_share"] > 0.9:
                continue
            card = stats["observed_cardinality"]
            uses = ["enrich", "qualify"] if card in ("many_to_one", "one_to_one") else ["qualify", "expand"]
            rel = {"id": f"{ds['id']}_to_{other['id']}", "label": f"{ds['label']} to {other['label']}",
                   "to": other["id"], "match": [[f["id"], g["id"]]], "uses": uses, "cardinality": card}
            ev = (f"{stats['unmatched_left']} of {stats['left_rows']} rows have no match; observed "
                  f"{card.replace('_', ' ')}; max {stats['matches_per_left']['max']} matches per row")
            _tool(ctx, "propose_change", {"kind": "dataset", "element_id": ds["id"],
                                          "edits": [{"op": "add_item", "path": "relationships", "value": rel}],
                                          "evidence": [ev, f"Same key column {f['source']}"],
                                          "needs_confirmation_by": "reviewer"})
            found.append(f"{other['label']} on {f['id']} = {g['id']} ({ev}; uses "
                         f"{', '.join(USE_SHORT[u] for u in uses)})")
            break
    if not found:
        return "no matching keys to other datasets found."
    return ("proposed " if brief else "Proposed relationships (reviewer must confirm uses):\n- ") + \
        ("; ".join(found) if brief else "\n- ".join(found))


def _explain(ds: dict, selection: dict, model: Model) -> str:
    lines = [f"**{ds['label']}** — one row = {ds['row_meaning'] or '(not defined)'}; identity: "
             f"{', '.join(ds['identity']) or '(not defined)'}."]
    sub = (selection or {}).get("sub") or ""
    rels = ds["relationships"]
    if sub.startswith("relationships/"):
        rels = [r for r in rels if r["id"] == sub.split("/", 1)[1]]
    for r in rels:
        lines.append("- " + describe_relationship(ds, r, model.dataset(r["to"])))
    dec = store.list_decisions(f"dataset:{ds['id']}", limit=8)
    if dec:
        lines.append("Recorded decisions:")
        lines += [f"- {d['text']}" for d in dec]
    return "\n".join(lines)


# ---------------------------------------------------------------- correction fix (Fix mode)

def draft_fix(correction_id: str, ctx: Ctx) -> str:
    corr = store.get_correction(correction_id)
    if not corr:
        return "Issue not found."
    trace = corr["trace"] or {}
    steps = trace.get("steps") or []
    step = steps[corr["step_index"]] if corr["step_index"] is not None and corr["step_index"] < len(steps) else None
    plan_dict = trace.get("plan")
    cs = ctx.ensure_cs(f"Fix {corr['id']}: {corr['question'][:50]}")
    store.update_change_set(cs, description=f"{corr['id']}: {corr['observed']} Expected: {corr['expected']}")
    model = ctx.model()
    lines = []

    if step and step.get("kind") == "relationship" and step.get("use") == "expand" and \
            corr["category"] == "wrong_rows_included" and plan_dict:
        _, ds_id, _, rel_id = re.split(r"[:/]", step["element"])
        rel = model.relationship(ds_id, rel_id)
        decisions = store.list_decisions(f"dataset:{ds_id}/relationships/{rel_id}")
        rejected = [d for d in decisions if d["type"] == "rejected" and "qualify" in d["text"].lower()]
        lines.append(f"Triage: **model defect**. Step {corr['step_index'] + 1} used “{rel['label']}” as Expand "
                     f"(keeps rows with no match), but the question asks for rows that *have* the value. "
                     f"The relationship allows only {', '.join(USE_SHORT[u] for u in rel['uses'])}.")
        if rejected:
            lines.append("Note: a similar proposal was rejected before — " + rejected[0]["text"])
        conv = [c["text"] for c in model.all("convention")]
        p = _tool(ctx, "propose_change", {
            "kind": "dataset", "element_id": ds_id,
            "edits": [{"op": "set", "path": f"relationships.{rel_id}.uses",
                       "value": list(dict.fromkeys(rel["uses"] + ["qualify"]))}],
            "summary": f"Add use Qualify to “{rel['label']}” (keep Expand for detail reports)",
            "evidence": [f"{corr['id']}: {corr['observed']}", f"Trace step: {step['text']}"] + conv[:1],
            "needs_confirmation_by": "reviewer"})
        lines.append(f"Proposed: {p.get('summary', p)}.")
        # regression example from the corrected plan, evaluated on the draft that includes the fix
        plan = Plan.model_validate(plan_dict)
        for r in plan.relations:
            if r.relationship == rel_id:
                r.use = "qualify"
        fixed_model = ctx.model()
        ds = fixed_model.dataset(plan.dataset)
        try:
            res = execute_plan(plan, fixed_model)
            keys_idx = [i for i, c in enumerate(res["columns"]) if c["key"] in ds["identity"]]
            key_set = sorted({"|".join(str(row[i]) for i in keys_idx) for row in res["rows"]}) if keys_idx else None
            row_count = res["row_count"]
        except (PlanError, QueryRejected):
            key_set, row_count = None, None
        ops = expected_operations(plan)
        ex_id = f"ex_{corr['id'].lower().replace('-', '_')}"
        ex = {"id": ex_id, "domain": ds["domain"], "question": corr["question"],
              "expects": {"dataset": plan.dataset, "operations": ops, "row_count": row_count, "key_set": key_set},
              "origin": corr["id"], "note": corr["expected"]}
        pe = _tool(ctx, "propose_change", {"kind": "verified_example", "element_id": ex_id,
                                           "edits": [{"op": "create", "value": ex}],
                                           "summary": f"Add regression example from {corr['id']}",
                                           "evidence": [f"Corrected plan returns {row_count} rows"],
                                           "needs_confirmation_by": "business_owner"})
        lines.append(f"Proposed regression example ({row_count} expected rows): {pe.get('summary', pe)}.")
        store.update_correction(corr["id"], triage="model_defect", change_set_id=cs, tests_added=[ex_id],
                                status="in_change_set")
    elif step and step.get("kind") == "filter" and "identifier" in step.get("text", "").lower():
        _tool(ctx, "ask_owner", {"about": step["element"], "ask_role": "business_owner", "blocking": False,
                                 "text": f"{corr['id']}: “{corr['question']}” — {step['text']}. Reporter says: "
                                         f"{corr['observed']} Should bare identifiers mean something else here?"})
        lines.append("Triage: **ambiguity** — the identifier default was applied. Asked the business owner whether "
                     "the default is right for this context.")
        store.update_correction(corr["id"], triage="ambiguity", change_set_id=cs, status="triaged")
    else:
        about = (step or {}).get("element") or corr.get("element") or "domain"
        _tool(ctx, "ask_owner", {"about": about, "ask_role": "reviewer",
                                 "text": f"{corr['id']}: {corr['observed']} Expected: {corr['expected']}. "
                                         f"Step: {(step or {}).get('text', 'whole answer')}"})
        lines.append("I could not match this to a known defect pattern, so I routed it to the reviewer with the trace.")
        store.update_correction(corr["id"], triage="needs_review", change_set_id=cs, status="triaged")
    lines.append(f"Everything is in change set {cs}; review it on the Change sets page.")
    return "\n".join(lines)
