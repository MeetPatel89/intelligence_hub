"""Priority-ordered context with a conservative, provider-independent input budget.

UTF-8 bytes are used as an upper-bound token estimate, with message overhead reserved.
Required definitions are never sliced or subjected to retrieval's top-k limit. When they
cannot fit, no model call is made and the caller can narrow the selection or raise the budget.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import os

from ihub_core import Message, ToolSpec

from . import refs, retrieval, store
from .model import Model


def token_cost(value) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=asdict)
    return len(text.encode("utf-8")) + 16


def request_cost(messages, tools: tuple[ToolSpec, ...]) -> int:
    neutral = [m if isinstance(m, Message) else Message.from_text(m["role"], m["content"]) for m in messages]
    return token_cost(neutral) + token_cost(tools) + 128


def input_budget() -> int:
    budget = int(os.environ.get("ASSISTANT_INPUT_TOKEN_BUDGET", "32768"))
    if budget < 1024:
        raise ValueError("ASSISTANT_INPUT_TOKEN_BUDGET must be at least 1024")
    return budget


def _selection_ref(selection: dict | None) -> str | None:
    if not selection or not selection.get("kind") or not selection.get("id"):
        return None
    return refs.make(selection["kind"], selection["id"]) + (
        "/" + selection["sub"] if selection.get("sub") else "")


def _dependencies(model: Model, ref: str) -> list[tuple[str, dict]]:
    """Definitions required to understand the selected implementation; no similarity cutoff."""
    found: dict[str, dict] = {}
    visited = {ref}

    def visit(target: str):
        if target in visited:
            return
        visited.add(target)
        body = refs.body_of(model, target)
        if body is not None:
            # A related dataset's source, grain and fields are dependencies. Its unrelated
            # outgoing relationships need not pull the entire domain into a single turn.
            found[target] = {k: v for k, v in body.items() if k != "relationships"}
            for field in body.get("fields", []):
                if field.get("values"):
                    visit(refs.make("vocabulary", field["values"]))

    kind, eid, sub, _ = refs.parse(ref)
    body = refs.body_of(model, ref)
    if not body:
        return []
    if kind == "dataset":
        parent = model.dataset(eid)
        if sub:
            needed = set(parent["identity"])
            if sub == "relationships":
                needed.update(a for a, _ in body["match"])
            found[f"dataset:{eid} (parent contract)"] = {
                k: v for k, v in parent.items() if k not in ("fields", "relationships")} | {
                "fields": [f for f in parent["fields"] if f["id"] in needed]}
        fields = [body] if sub == "fields" else parent["fields"] if not sub else []
        for field in fields:
            if field.get("values"):
                visit(refs.make("vocabulary", field["values"]))
        relationships = [body] if sub == "relationships" else body.get("relationships", [])
        for relationship in relationships:
            visit(refs.make("dataset", relationship["to"]))
        visit(refs.make("domain", parent["domain"]))
    elif kind == "verified_example":
        visit(refs.make("dataset", body["expects"]["dataset"]))
    elif kind == "reference_query":
        if body.get("implements"):
            visit(body["implements"])
        for param in body["parameters"]:
            visit(refs.make("dataset", param["field"].split(".", 1)[0]))
    elif kind == "domain" and body.get("identifier_default"):
        visit(refs.make("dataset", body["identifier_default"]["field"].split(".", 1)[0]))
    return list(found.items())


def build(selection: dict | None, cs_id: str | None, model: Model, user: dict, *,
          system: str, tools: tuple[ToolSpec, ...], messages: list[dict] | None = None,
          workbench: dict | None = None) -> dict:
    messages = messages or []
    for message in messages:
        if message.get("role") not in ("user", "assistant") or not isinstance(message.get("content"), str):
            raise ValueError("Conversation messages must have a user or assistant role and text content")
    messages = [{"role": m["role"], "content": m["content"]} for m in messages]
    latest = messages[-1:] or [{"role": "user", "content": "Explain the current selection."}]
    query = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    budget = input_budget()
    sections: list[dict] = []

    def add(priority: int, title: str, content, required: bool = False):
        body = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        sections.append({"priority": priority, "title": title, "text": f"## {title}\n{body}", "required": required})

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
    if selected:
        kind, eid, _, _ = refs.parse(ref)
        if kind == "dataset":
            domain = model.dataset(eid)["domain"]
        elif kind == "domain":
            domain = eid
        certification = certs.get(ref, {"state": "uncertified"})
        if refs.body_of(published, ref) != selected:
            certification = {"state": "draft", "published": certification}
        add(2, f"Current selection ({ref})", {"definition": selected, "certification": certification}, True)
    elif ref:
        add(2, "Current selection", {"ref": ref, "note": "No definition exists in this model"}, True)
    if cs_id:
        for proposal in store.list_proposals(cs_id):
            add(3, f"Active change set proposal {proposal['id']}", {k: proposal[k] for k in (
                "summary", "status", "refs", "needs_confirmation_by", "evidence")})
    for question in store.list_questions(status="open"):
        about = question["about"]
        if (cs_id and question["change_set_id"] == cs_id) or (ref and (about == ref or about.startswith(ref + "/"))):
            add(3, f"Open question {question['id']}", {k: question[k] for k in (
                "about", "text", "ask_role", "blocking", "options")})
    if selected:
        for dep_ref, body in _dependencies(model, ref):
            add(4, f"Required dependency {dep_ref}", body, True)
        for decision in store.list_decisions(ref, limit=20):
            add(5, f"Decision log (memory) {decision['id']}", {k: decision[k] for k in (
                "element", "type", "text", "author", "element_changed")})
    for convention in model.all("convention"):
        if convention["domain"] == domain:
            add(6, f"Domain convention {convention['id']}", convention["text"])
    retrieved = retrieval.search(model, query, domain=domain) if query else {
        "hits": [], "mode": "lexical", "warnings": []}
    for hit in retrieved["hits"]:
        add(7, f"Catalog candidate {hit['ref']}", hit)
    add(7, "Catalog overview", [{"id": d["id"], "label": d["label"], "row_meaning": d["row_meaning"]}
                                for d in model.datasets(domain)])
    sections.sort(key=lambda section: section["priority"])

    def prompt(items):
        context = "\n\n".join(s["text"] for s in items)
        return {"role": "system", "content": system + "\n\n" + context}

    required = [s for s in sections if s["required"]]
    required_cost = request_cost([prompt(required)] + latest, tools)
    blocked = required_cost > budget
    # Leave room for returned tool data and opaque provider continuation items.
    # Required SQL and definitions always take precedence over this soft reserve.
    reserve = min(12288, budget // 3, max(0, budget - required_cost))
    context_limit = budget - reserve
    omitted = []
    history = list(latest)
    recent_start = len(messages) - 1
    if not blocked:
        for index in range(len(messages) - 2, max(-1, len(messages) - 8), -1):
            candidate = [messages[index]] + history
            if request_cost([prompt(required)] + candidate, tools) > context_limit:
                break
            history = candidate
            recent_start = index
    older = messages[:max(0, recent_start)]
    summary = None
    if older and not blocked:
        excerpts = [{"role": m["role"], "excerpt": m["content"][:240]} for m in older[-12:]]
        summary = {"role": "assistant", "content": "Earlier conversation excerpts (abbreviated; may omit details):\n"
                   + json.dumps(excerpts, ensure_ascii=False)}
        if request_cost([prompt(required), summary] + history, tools) <= context_limit:
            history.insert(0, summary)
        else:
            summary = None
    if older and not summary:
        omitted.append(f"Conversation history ({len(older)} older turns)")
    # Recent conversation is more useful to a follow-up than additional search hits.
    selected_sections = list(required)
    for section in sections:
        if section["required"]:
            continue
        candidate = sorted(selected_sections + [section], key=lambda s: s["priority"])
        if not blocked and request_cost([prompt(candidate)] + history, tools) <= context_limit:
            selected_sections = candidate
        else:
            omitted.append(section["title"])
    used = request_cost([prompt(selected_sections)] + history, tools)
    return {"system": system, "context": "\n\n".join(s["text"] for s in selected_sections),
            "sections": [s["title"] for s in selected_sections], "messages": history,
            "required_context": "\n\n".join(s["text"] for s in required),
            "required_sections": [s["title"] for s in required],
            "retrieval": {"mode": retrieved["mode"], "refs": [h["ref"] for h in retrieved["hits"]],
                          "warnings": retrieved["warnings"]},
            "budget": {"limit": budget, "used": used, "estimator": "utf8_upper_bound", "blocked": blocked,
                       "required": required_cost, "tool_reserve": reserve,
                       "omitted": omitted, "history_summarized": bool(summary)}}
