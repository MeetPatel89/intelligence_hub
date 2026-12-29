"""Numeric model call records in the catalog's store. No prompt or response bodies."""
from datetime import datetime, timezone

from ihub_core import Calibration, ModelProfile
from ihub_core.tokens import percentile
import sqlalchemy as sa

from .db import catalog_conn
from .storage.tables import model_calls as calls


def record(row):
    """Add one call and return its number. The time is the application's, in UTC to the millisecond."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    with catalog_conn() as c:
        return c.execute(calls.insert().values({"created_at": stamp, **row})).inserted_primary_key[0]


def recent(model, operation, method, domain=None):
    where = [calls.c.model == model, calls.c.operation == operation, calls.c.method == method,
             calls.c.error.is_(None), calls.c.usage_source == "reported"]
    if domain is not None:
        where.append(calls.c.domain == domain)

    # Each distribution has its own bounded window. Opaque continuation calls do
    # not evict otherwise eligible cold-start calibration samples.
    def series(conn, value, *condition):
        return conn.column(sa.select(value).where(*where, *condition).order_by(calls.c.id.desc()).limit(200))[::-1]

    def ratio(scale, upper, lower):
        return scale * sa.cast(upper, sa.Float) / lower

    with catalog_conn() as c:
        ratios = series(c, ratio(1.0, calls.c.input_tokens, calls.c.raw_estimate), calls.c.opaque_messages == 0,
                        calls.c.raw_estimate > 0, calls.c.method != "provider")
        outputs = series(c, calls.c.output_tokens, calls.c.output_tokens > 0)
        retained = series(c, calls.c.retention_sample, calls.c.retention_sample.is_not(None))
        errors = series(c, ratio(100.0, sa.func.abs(calls.c.input_error), calls.c.input_tokens), calls.c.input_tokens > 0)
    return ratios, outputs, retained, errors


def summary(group_by="feature", domain=None, profiles=None):
    groups = {"feature": calls.c.feature, "model": calls.c.model, "author": calls.c.author,
              # Written out, not bound: SQL Server must see the grouped and the selected expression as one.
              "day": sa.func.substring(calls.c.created_at, sa.literal_column("1"), sa.literal_column("10"))}
    if group_by not in groups:
        raise ValueError("Choose feature, model, author or day for usage grouping")
    where = [calls.c.domain == domain] if domain is not None else []

    def total(column):
        return sa.func.sum(sa.func.coalesce(column, 0))

    def count(condition):
        return sa.func.sum(sa.case((condition, 1), else_=0))

    name = groups[group_by].label("name")
    sums = [sa.func.count().label("calls"), sa.func.sum(calls.c.attempts).label("attempts"),
            sa.func.sum(calls.c.execution_tokens).label("execution_tokens"),
            total(calls.c.input_tokens).label("input_tokens"), total(calls.c.output_tokens).label("output_tokens"),
            total(calls.c.cached_input_tokens).label("cached_input_tokens"),
            total(calls.c.reasoning_tokens).label("reasoning_tokens"),
            total(calls.c.cache_write_tokens).label("cache_write_tokens"),
            total(calls.c.unattributed_tokens).label("unattributed_tokens"),
            sa.func.sum(calls.c.cost_micro_usd).label("priced_micro_usd"),
            count(calls.c.cost_micro_usd.is_(None)).label("unpriced_calls"),
            sa.func.sum(calls.c.cost_estimated).label("estimated_cost_calls"),
            count(calls.c.usage_source == "estimated").label("estimated_usage_calls"),
            sa.func.sum(calls.c.request_bytes).label("request_bytes"),
            sa.func.sum(calls.c.response_bytes).label("response_bytes"),
            count(calls.c.error.is_not(None)).label("errors")]
    with catalog_conn() as c:
        totals = [dict(r) for r in c.all(sa.select(name, *sums).where(*where).group_by(groups[group_by])
                                         .order_by(groups[group_by]))]
        models = c.all(sa.select(calls.c.model, calls.c.operation, calls.c.method).where(*where).distinct()
                       .order_by(calls.c.model, calls.c.operation, calls.c.method))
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
