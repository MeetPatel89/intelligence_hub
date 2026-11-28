"""Numeric model call records in the catalog database. No prompt or response bodies."""
from ihub_core import Calibration, ModelProfile
from ihub_core.tokens import percentile

from .db import catalog_conn

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_calls (
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, feature TEXT NOT NULL, operation TEXT NOT NULL,
 model TEXT NOT NULL, author TEXT, domain TEXT, raw_estimate INTEGER NOT NULL, estimated_input INTEGER NOT NULL,
 method TEXT NOT NULL, factor REAL NOT NULL, opaque_messages INTEGER NOT NULL, opaque_tokens INTEGER NOT NULL,
 anchored INTEGER NOT NULL, retention_sample REAL, usage_source TEXT NOT NULL,
 input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER, cache_write_tokens INTEGER,
 reasoning_tokens INTEGER, unattributed_tokens INTEGER, execution_tokens INTEGER NOT NULL,
 input_error INTEGER, cost_micro_usd INTEGER, cost_estimated INTEGER NOT NULL, request_bytes INTEGER NOT NULL,
 response_bytes INTEGER NOT NULL, attempts INTEGER NOT NULL, duration_ms REAL NOT NULL, error TEXT,
 created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS model_calls_calibration ON model_calls(model, operation, method, id DESC);
CREATE INDEX IF NOT EXISTS model_calls_run ON model_calls(run_id, id);
CREATE INDEX IF NOT EXISTS model_calls_domain ON model_calls(domain, id);
"""


def record(row):
    with catalog_conn() as c:
        columns = ", ".join(row)
        values = ", ".join("?" for _ in row)
        cur = c.execute(f"INSERT INTO model_calls ({columns}) VALUES ({values})", tuple(row.values()))
        return cur.lastrowid


def recent(model, operation, method, domain=None):
    where = "model=? AND operation=? AND method=? AND error IS NULL AND usage_source='reported'"
    args = [model, operation, method]
    if domain is not None:
        where += " AND domain=?"
        args.append(domain)
    # Each distribution has its own bounded window. Opaque continuation calls do
    # not evict otherwise eligible cold-start calibration samples.
    def series(conn, expr, condition):
        rows = conn.execute(f"SELECT {expr} FROM model_calls WHERE {where} AND {condition} ORDER BY id DESC LIMIT 200", args)
        return [r[0] for r in rows][::-1]
    with catalog_conn() as c:
        ratios = series(c, "1.0*input_tokens/raw_estimate", "opaque_messages=0 AND raw_estimate>0 AND method!='provider'")
        outputs = series(c, "output_tokens", "output_tokens>0")
        retained = series(c, "retention_sample", "retention_sample IS NOT NULL")
        errors = series(c, "100.0*abs(input_error)/input_tokens", "input_tokens>0")
    return ratios, outputs, retained, errors


def summary(group_by="feature", domain=None, profiles=None):
    groups = {"feature": "feature", "model": "model", "author": "author", "day": "substr(created_at,1,10)"}
    if group_by not in groups:
        raise ValueError("Choose feature, model, author or day for usage grouping")
    clause, args = (" WHERE domain=?", (domain,)) if domain is not None else ("", ())
    sums = """count(*) AS calls, sum(attempts) AS attempts, sum(execution_tokens) AS execution_tokens,
        sum(coalesce(input_tokens,0)) AS input_tokens, sum(coalesce(output_tokens,0)) AS output_tokens,
        sum(coalesce(cached_input_tokens,0)) AS cached_input_tokens, sum(coalesce(reasoning_tokens,0)) AS reasoning_tokens,
        sum(coalesce(cache_write_tokens,0)) AS cache_write_tokens, sum(coalesce(unattributed_tokens,0)) AS unattributed_tokens,
        sum(cost_micro_usd) AS priced_micro_usd, sum(cost_micro_usd IS NULL) AS unpriced_calls,
        sum(cost_estimated) AS estimated_cost_calls, sum(usage_source='estimated') AS estimated_usage_calls,
        sum(request_bytes) AS request_bytes, sum(response_bytes) AS response_bytes, sum(error IS NOT NULL) AS errors"""
    with catalog_conn() as c:
        rows = c.execute(f"SELECT {groups[group_by]} AS name, {sums} FROM model_calls {clause} GROUP BY name ORDER BY name", args)
        totals = [dict(r) for r in rows]
        models = c.execute(f"SELECT DISTINCT model, operation, method FROM model_calls {clause} ORDER BY model, operation, method", args).fetchall()
    stats = []
    for model, operation, method in models:
        ratios, _, _, errors = recent(model, operation, method, domain)
        provider = model.partition(":")[0]
        default = ModelProfile(family=provider if provider in ("openai", "anthropic") else None)
        profile = (profiles or {}).get(model, default)
        stats.append({"model": model, "operation": operation, "method": method, "samples": len(ratios),
                      "factor": 1.0 if method == "provider" else Calibration(ratios).factor(profile),
                      "median_error_pct": percentile(errors, .5), "p95_error_pct": percentile(errors, .95)})
    return {"group_by": group_by, "groups": totals, "calibration": stats}
