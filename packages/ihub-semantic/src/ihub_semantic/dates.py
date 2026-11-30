"""Explicit dates and date ranges in a question, for the offline planner.

Recognized: "between X and Y", "from X to|until|through Y", "after X", "since X", "before X", "until X",
"on X", "in <month> <year>" and "in <year>". A date is ISO (2025-09-01) or written out ("1st September
2025", "September 1, 2025", "1 Sep 2025"). Relative dates ("last month") and numeric dates with slashes,
whose day and month order is ambiguous, are reported as not applied rather than guessed.
"""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
import re

MONTHS = {name: i for i, names in enumerate([
    (), ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"),
    ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
    ("december", "dec")]) for name in names}
_MONTH = r"(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
DATE = (rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|{_DAY}\s+(?:of\s+)?{_MONTH},?\s+\d{{4}}|{_MONTH}\s+{_DAY},?\s+\d{{4}})")
RANGES = [
    ("between", re.compile(rf"\bbetween\s+({DATE})\s+and\s+({DATE})", re.I)),
    ("between", re.compile(rf"\bfrom\s+({DATE})\s+(?:to|until|till|through|thru)\s+({DATE})", re.I)),
    ("gt", re.compile(rf"\bafter\s+({DATE})", re.I)),
    ("gte", re.compile(rf"\b(?:since|on or after|from)\s+({DATE})", re.I)),
    ("lt", re.compile(rf"\bbefore\s+({DATE})", re.I)),
    ("lte", re.compile(rf"\b(?:until|till|through|on or before|by)\s+({DATE})", re.I)),
    ("eq", re.compile(rf"\bon\s+({DATE})", re.I)),
    ("month", re.compile(rf"\bin\s+({_MONTH})\s+(\d{{4}})\b", re.I)),
    ("year", re.compile(r"\bin\s+((?:19|20)\d{2})\b", re.I)),
]
UNSUPPORTED = re.compile(r"\b(?:(?:last|this|next|past|previous)\s+(?:\d+\s+)?(?:day|week|month|quarter|year)s?|"
                         r"yesterday|today|tomorrow|ytd|year to date|\d{1,2}/\d{1,2}/\d{2,4})\b", re.I)


@dataclass
class DateCondition:
    op: str
    values: list[str]
    span: tuple[int, int]
    text: str


def parse_date(text: str) -> str | None:
    """ISO form of one written date, or None when it is not a real date."""
    text = text.strip().lower().replace(",", " ")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return date.fromisoformat(text).isoformat()
        words = [w.rstrip(".") for w in text.split() if w != "of"]
        if words[0] in MONTHS:
            month, day, year = MONTHS[words[0]], words[1], words[2]
        else:
            day, month, year = words[0], MONTHS[words[1]], words[2]
        return date(int(year), month, int(re.sub(r"\D", "", day))).isoformat()
    except (ValueError, KeyError, IndexError):
        return None


def find_dates(question: str, consumed: list[tuple[int, int]]) -> tuple[list[DateCondition], list[str]]:
    """Date conditions in the question, and phrases that look like dates but cannot be applied."""
    found: list[DateCondition] = []
    invalid: list[str] = []
    taken = list(consumed)
    for op, pattern in RANGES:
        for m in pattern.finditer(question):
            if any(m.start() < end and m.end() > start for start, end in taken):
                continue
            if op == "month":
                year, month = int(m[2]), MONTHS[m[1].lower().rstrip(".")]
                values = [date(year, month, 1).isoformat(), date(year, month, monthrange(year, month)[1]).isoformat()]
                op_out = "between"
            elif op == "year":
                values, op_out = [f"{m[1]}-01-01", f"{m[1]}-12-31"], "between"
            else:
                values, op_out = [parse_date(g) for g in m.groups()], op
                if None in values:
                    invalid.append(m[0])
                    taken.append((m.start(), m.end()))
                    continue
            taken.append((m.start(), m.end()))
            found.append(DateCondition(op_out, values, (m.start(), m.end()), m[0]))
    unapplied = invalid + [m[0] for m in UNSUPPORTED.finditer(question)
                           if not any(m.start() < end and m.end() > start for start, end in taken)]
    return found, unapplied
