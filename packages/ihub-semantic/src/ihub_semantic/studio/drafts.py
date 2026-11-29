"""Selective Studio proposals share an ordinary catalog draft with its human editors."""
from dataclasses import dataclass
import json

from .. import refs, store
from ..db import catalog_conn
from ..diff import apply, diff
from ..model import Model
from .contracts import dependencies


class Stale(ValueError):
    pass


def selective(session):
    return session["context"].get("staging") == "selective"


def target(cs):
    if cs and (store.get_change_set(cs) or {}).get("status") != "open":
        raise Stale("Select an open change set to stage these findings.")
    return store.get_model(cs)


def propose(session_id, cs, kind, eid, actor, **changes):
    proposal = store.add_proposal(cs, kind, eid, channel="studio", author=actor,
                                  evidence=[{"session": session_id}], **changes)
    if proposal:
        with catalog_conn() as c:
            c.execute("INSERT INTO studio_selected_proposals VALUES(?,?)", (proposal["id"], session_id))


@dataclass
class Selection:
    revision: str
    roots: list[str]
    candidates: dict
    staged: dict

    @classmethod
    def load(cls, sid):
        with catalog_conn() as c:
            row = c.execute("SELECT draft_revision,roots,candidates,staged FROM studio_selections WHERE session_id=?",
                            (sid,)).fetchone()
        return cls(row[0], *(json.loads(v) for v in row[1:])) if row else cls("", [], {}, {})

    def save(self, sid):
        with catalog_conn() as c:
            c.execute("INSERT OR REPLACE INTO studio_selections VALUES (?,?,?,?,?)",
                      (sid, self.revision, json.dumps(self.roots), json.dumps(self.candidates), json.dumps(self.staged)))

    def check(self, model, expected=None):
        if self.revision != refs.digest(model.elements) or (expected is not None and self.revision != expected):
            raise Stale("The target draft changed. Refresh findings and review the current objects.")

    def baseline(self, current: Model):
        # Reproduce our generated delta against its original input. Independent edits
        # on existing objects also inform extraction; edits on our proposals survive
        # when the next generated delta is three-way merged into the actual draft.
        base = current.copy()
        base.version = store.published_version()
        for ref, entry in self.staged.items():
            kind, eid, _, _ = refs.parse(ref)
            original = entry["base"]
            if original is not None:
                original, _ = apply(current.get(kind, eid), diff(entry["generated"], original))
            base.put(kind, eid, original)
        return base

    def preview(self, current):
        model = current.copy()
        for ref, body in self.candidates.items():
            kind, eid, _, _ = refs.parse(ref)
            if ref not in self.staged and not current.get(kind, eid):
                model.put(kind, eid, body)
        return model

    def sync(self, session, generated, baseline, findings, actor, *, roots=None):
        """Update only selected objects and their required dependencies, atomically with the session."""
        cs = session["cs_id"]
        available = {f["ref"] for f in findings if f["type"] != "table" and not f["ref"].startswith("technical:")}
        self.roots = sorted((set(self.roots) if roots is None else set(roots)) & available)
        self.candidates = {}
        for ref in available:
            kind, eid, _, _ = refs.parse(ref)
            self.candidates[refs.make(kind, eid)] = generated.get(kind, eid)
        if self.roots and not cs:
            cs = store.create_change_set(session["title"], actor)["id"]
        needed = set()

        def include(ref):
            kind, eid, _, _ = refs.parse(ref)
            parent = refs.make(kind, eid)
            if parent in needed or parent not in self.candidates:
                return
            needed.add(parent)
            doc = self.candidates[parent]
            if doc.get("domain"):
                include("domain:" + doc["domain"])
            for dep in dependencies(kind, doc):
                include(dep)
            if kind == "dataset":
                for field in doc["fields"]:
                    if field.get("values"):
                        include("vocabulary:" + field["values"])
                for rel in doc["relationships"]:
                    include("dataset:" + rel["to"])

        for ref in self.roots:
            include(ref)
        for ref in sorted(needed | self.staged.keys()):
            kind, eid, _, _ = refs.parse(ref)
            previous = self.staged.get(ref)
            original = previous["base"] if previous else baseline.get(kind, eid)
            before = previous["generated"] if previous else original
            after = self.candidates[ref] if ref in needed else original
            if before != after:
                propose(session["id"], cs, kind, eid, actor, base=before, use_base=True, after=after)
            if ref in needed:
                self.staged[ref] = {"base": original, "generated": after}
            else:
                del self.staged[ref]
        self.revision = refs.digest(store.get_model(cs).elements)
        self.save(session["id"])
        return cs


def authoring_base(session):
    if selective(session):
        return Selection.load(session["id"]).baseline(target(session["cs_id"]))
    return store.published_model()


def visible_decisions(decisions, findings, roots):
    relevant = {q for f in findings if f["ref"] in roots for q in f["queries"]}
    return [d for d in decisions if set(d["queries"]) & relevant]
