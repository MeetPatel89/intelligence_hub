"""Structural diff and patch for catalog elements.

Lists of dicts that all carry an "id" are compared by id, so a change to one field or
relationship is an atomic change that can be applied onto a draft that has since changed
elsewhere. Every change records its expected "before" value, which is how conflicts are detected.

A path is a list of segments: a str is a dict key, {"id": x} selects an item of a keyed list,
and "__order__" addresses the id order of a keyed list.
"""

from __future__ import annotations

import copy
from typing import Any

ORDER = "__order__"


def is_keyed_list(v: Any) -> bool:
    return isinstance(v, list) and len(v) > 0 and all(isinstance(x, dict) and "id" in x for x in v)


def _keyed(a: Any, b: Any) -> bool:
    if not (isinstance(a, list) or a is None) or not (isinstance(b, list) or b is None):
        return False
    a, b = a or [], b or []
    return (is_keyed_list(a) or not a) and (is_keyed_list(b) or not b) and (a or b) != []


def diff(before: Any, after: Any, path: list | None = None) -> list[dict]:
    path = path or []
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        out: list[dict] = []
        keys = list(before.keys()) + [k for k in after.keys() if k not in before]
        for k in keys:
            out += diff(before.get(k), after.get(k), path + [k])
        return out
    if path and _keyed(before, after):
        before, after = before or [], after or []
        bmap = {x["id"]: x for x in before}
        amap = {x["id"]: x for x in after}
        out = []
        for x in before:
            out += diff(x, amap.get(x["id"]), path + [{"id": x["id"]}])
        for x in after:
            if x["id"] not in bmap:
                out.append({"path": path + [{"id": x["id"]}], "before": None, "after": x})
        common_b = [x["id"] for x in before if x["id"] in amap]
        common_a = [x["id"] for x in after if x["id"] in bmap]
        if common_b != common_a:
            out.append({"path": path + [ORDER], "before": common_b, "after": common_a})
        return out
    return [{"path": path, "before": before, "after": after}]


def get_at(doc: Any, path: list) -> Any:
    cur = doc
    for seg in path:
        if cur is None:
            return None
        if seg == ORDER:
            return [x["id"] for x in cur or []]
        if isinstance(seg, dict):
            cur = next((x for x in cur or [] if x.get("id") == seg["id"]), None)
        else:
            cur = cur.get(seg) if isinstance(cur, dict) else None
    return cur


def set_at(doc: Any, path: list, value: Any) -> Any:
    """Return a copy of doc with value set at path (None removes)."""
    return _set_at(doc, path, value)


def _set_at(doc: Any, path: list, value: Any) -> Any:
    if not path:
        return copy.deepcopy(value)
    seg, rest = path[0], path[1:]
    if seg == ORDER:
        order = {i: n for n, i in enumerate(value)}
        return sorted(doc or [], key=lambda x: order.get(x["id"], len(order)))
    if isinstance(seg, dict):
        items = list(doc or [])
        idx = next((n for n, x in enumerate(items) if x.get("id") == seg["id"]), None)
        if idx is None:
            if not rest and value is not None:
                items.append(copy.deepcopy(value))
            elif rest:
                raise KeyError(f"item {seg['id']} not found")
            return items
        if not rest and value is None:
            del items[idx]
        else:
            items[idx] = _set_at(items[idx], rest, value)
        return items
    obj = dict(doc or {})
    if not rest and value is None:
        obj.pop(seg, None)
        return obj
    obj[seg] = _set_at(obj.get(seg), rest, value)
    return obj


def apply(doc: Any, changes: list[dict]) -> tuple[Any, list[dict]]:
    """Apply changes; returns (new_doc, conflicts). A conflicting change is skipped."""
    conflicts = []
    for ch in changes:
        current = get_at(doc, ch["path"]) if ch["path"] else doc
        if current == ch["after"]:
            continue
        if current != ch["before"] and not (ch["path"] and ch["path"][-1] == ORDER):
            conflicts.append({**ch, "current": current})
            continue
        try:
            doc = _set_at(doc, ch["path"], ch["after"])
        except KeyError:
            conflicts.append({**ch, "current": None})
    return doc, conflicts


def parse_dotted(doc: Any, dotted: str) -> list:
    """Turn "relationships.covers_product_line.uses" into a path, resolving keyed-list ids against doc."""
    path: list = []
    cur = doc
    for part in dotted.split("."):
        if isinstance(cur, list):
            seg = {"id": part}
            path.append(seg)
            cur = get_at(cur, [seg])
        else:
            path.append(part)
            cur = cur.get(part) if isinstance(cur, dict) else None
    return path


def path_str(path: list) -> str:
    return ".".join(s["id"] if isinstance(s, dict) else str(s) for s in path)
