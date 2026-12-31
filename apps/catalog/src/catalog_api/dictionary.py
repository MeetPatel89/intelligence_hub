"""Start a catalog from a data dictionary, and have a model write what it leaves out (`/api/dictionary`).

The page sends a file twice: to `check`, which writes nothing and says what importing it would do under each
choice, and to `import`, with the `token` of the check the person read. The server keeps no file in between.
Both stream their steps to a client that asks for a stream (`streaming.respond`).

What an import made is one record (`ihub_semantic.imports`). A model's work on it, the fill-in, is long, so it
runs beside requests on a thread of its own and the page reads how far it is from the record. Stopping it,
its budget and a restart lose nothing, and a person continues it (`ihub_semantic.gapfill`).

Tables picked in the Technical catalog are published together the same way (`/api/technical/datasets`): a
check that writes nothing, then one change set with the token of that check, recorded as an import of kind
"tables". The request names the tables instead of sending a file.

Who may do what: any editor checks a file and imports it for review. Publishing an import at once, which is
what leaves definitions unreviewed, is for developers and reviewers, and `CATALOG_QUICK_PUBLISH=false` turns
it off for everyone. The same holds for tables.
"""
from __future__ import annotations

import io
import re
import threading
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, StringConstraints, ValidationError, field_validator

from ihub_semantic import ai, config, dictionary, gapfill, imports, store
from ihub_semantic.budgets import DescribingBudget
from ihub_semantic.sources import active_source

from . import dictionary_files, streaming
from .auth import editor

router = APIRouter(prefix="/api/dictionary", tags=["Data dictionary"], dependencies=[Depends(editor)])
tables_router = APIRouter(prefix="/api/technical/datasets", tags=["Technical catalog"], dependencies=[Depends(editor)])
PICKED = 2_000  # tables one request may name: the most CATALOG_DICTIONARY_MAX_DATASETS can be set to

Name = Annotated[str, StringConstraints(min_length=1, max_length=200)]
# What a column of a file may hold, as the page names each where a person says what a header means.
COLUMN_LABELS = {
    "type": "Kind of row (domain, table, column, query, relationship)", "domain": "Domain",
    "domain_description": "Domain description", "table": "Table name", "table_label": "Table label",
    "table_description": "Table description", "column": "Column name", "name": "Name of the row's own object",
    "label": "Label (business name)", "description": "Description", "synonyms": "Synonyms",
    "row_meaning": "What one row is", "key": "Key column (yes or no)", "question": "Example question",
    "sql": "SQL of a query example", "from_table": "Relationship: table that holds the key",
    "from_columns": "Relationship: its key columns", "to_table": "Relationship: table referred to",
    "to_columns": "Relationship: the columns referred to", "cardinality": "Relationship: cardinality",
}


class Choices(BaseModel):
    """What the person importing chose, sent as JSON beside the file."""
    scope: Literal["dictionary", "everything"] = Field(
        default="dictionary", description="How much comes in: what the file describes, or every table and column "
                                          "the source connection can read.")
    domains: list[Name] | None = Field(default=None, max_length=500,
                                       description="The file's domains to bring in; all of them when left out.")
    rest_domain: Name = Field(default=dictionary.REST_DOMAIN,
                              description="With everything: the domain of tables the file does not describe.")
    publish: Literal["now", "review"] = Field(
        default="now", description="now publishes at once and marks each definition unreviewed; review leaves "
                                   "proposals in a change set.")
    restore: bool = Field(default=False, description="Bring back what the file describes and someone removed.")
    fill: bool = Field(default=False, description="Afterwards, have a model write the text that is missing.")
    mapping: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="What a person said a sheet's headers hold: {sheet: {header: column}}, "
                                          '"" to leave a header out.')
    default_domain: str | None = Field(default=None, max_length=200,
                                       description="The domain of rows that name none.")
    token: str | None = Field(default=None, max_length=128,
                              description="With import: the token of the check the person read.")

    @field_validator("mapping")
    @classmethod
    def bounded(cls, mapping):
        if len(mapping) > dictionary_files.MAX_SHEETS or any(len(headers) > dictionary_files.MAX_COLUMNS
                                                             for headers in mapping.values()):
            raise ValueError("too many sheets or headers")
        return mapping


class Scope(BaseModel):
    """What to have a model describe: whole domains, and datasets by name."""
    domains: list[Name] = Field(default_factory=list, max_length=gapfill.SCOPE_NAMES)
    datasets: list[Name] = Field(default_factory=list, max_length=gapfill.SCOPE_NAMES)


class Picked(BaseModel):
    """Tables picked in the Technical catalog to publish as datasets together, and how."""
    tables: list[Name] = Field(min_length=1, max_length=PICKED,
                               description="The source tables, by name. One that has a dataset in the domain is "
                                           "left as it is, and one the source lacks is left out; both are listed.")
    domain: Name = Field(description="The domain of the catalog the datasets go into.")
    publish: Literal["now", "review"] = Field(
        default="now", description="now publishes at once and marks each definition unreviewed; review leaves "
                                   "proposals in a change set.")
    fill: bool = Field(default=False, description="Afterwards, have a model write the text that is missing.")
    cs_id: str | None = Field(default=None, max_length=64,
                              description="With review: the open change set the drafts are added to. One is "
                                          "opened when left out.")
    token: str | None = Field(default=None, max_length=128,
                              description="With publish: the token of the check the person read.")


def publish_now(user: dict, tables: bool = False) -> dict:
    """Whether this person may publish an import, or tables they picked, at once, and why not."""
    what, yours = ("tables", "Yours are") if tables else ("an import", "Yours is")
    if not config.QUICK_PUBLISH:
        return {"allowed": False, "reason": f"Publishing {what} at once is turned off for this workspace "
                                            f"(CATALOG_QUICK_PUBLISH). {'They' if tables else 'Imports'} are left "
                                            "for review."}
    if user["role"] not in dictionary.QUICK_ROLES:
        return {"allowed": False, "reason": f"Publishing {what} at once is for developers and reviewers. "
                                            f"{yours} left for one of them to review."}
    return {"allowed": True, "reason": None}


def _choices(options: str) -> Choices:
    try:
        return Choices.model_validate_json(options or "{}")
    except ValidationError as error:
        first = error.errors()[0]
        raise HTTPException(422, f"options: {'.'.join(str(part) for part in first['loc'])}: {first['msg']}") from None


def _upload(file: UploadFile) -> tuple[str, bytes]:
    """An upload's name without its folders, and its content, read up to one byte past what a file may be."""
    name = re.split(r"[\\/]", file.filename or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()[:200] or "data dictionary"
    return name, file.file.read(dictionary_files.MAX_BYTES + 1)


def _read(name: str, data: bytes, choices: Choices) -> dictionary.Dictionary:
    with dictionary_files.opened(name, io.BytesIO(data)) as sheets:
        return dictionary.read(sheets, title=name, mapping=choices.mapping, default_domain=choices.default_domain)


def _options(choices: Choices, publish: bool) -> dictionary.Options:
    return dictionary.Options(scope=choices.scope, domains=None if choices.domains is None else tuple(choices.domains),
                              rest_domain=choices.rest_domain, publish=publish, restore=choices.restore,
                              fill=choices.fill)


def launch(record: dict) -> dict:
    """Have a queued fill-in done beside requests, with the services of this deployment. The thread starts
    with no request's context: closing the page that asked for it does not stop it, `stop` does."""
    if record.get("fill_state") != "queued":
        return record
    services = ai.current()

    def worker():
        with ai.use(services):
            gapfill.work(record["id"])
    threading.Thread(target=worker, name=f"fill-{record['id']}", daemon=True).start()
    return record


def _record(import_id: str) -> dict:
    record = imports.get(import_id)
    if record is None:
        raise HTTPException(404, "No such import")
    return record


@router.get("")
def overview(user=Depends(editor)):
    """What the import page shows before a file is chosen: what a file may be, who may publish at once, whether
    a model can fill gaps and within what budget, how large the catalog and the source are, and the last imports."""
    services = ai.current()
    budget = services.describing or DescribingBudget.from_env()
    source, model = active_source(), store.published_model()
    return {"formats": list(dictionary_files.FORMATS), "max_bytes": dictionary_files.MAX_BYTES,
            "max_rows": config.DICTIONARY_MAX_ROWS, "limit": config.DICTIONARY_MAX_DATASETS,
            "rest_domain": dictionary.REST_DOMAIN,
            "columns": [{"name": name, "label": COLUMN_LABELS[name]} for name in dictionary.COLUMNS],
            "publish_now": publish_now(user),
            "fill": {"available": gapfill.available(), "model": getattr(services.chat, "model_id", None),
                     "budget": {"max_model_calls": budget.max_model_calls,
                                "max_cost_micro_usd": budget.max_cost_micro_usd}},
            "catalog": {"domains": len(model.all("domain")), "datasets": len(model.datasets())},
            "source": {"vendor": source.vendor, "connection": config.CONNECTION,
                       "discovery": source.discovery_status()},
            "imports": imports.recent(5)}


@router.get("/template")
def template(format: Literal["csv", "xlsx", "json"] = "xlsx"):
    """A small filled data dictionary of the licensing sample to start from, in one of the formats read."""
    name, media, content = dictionary_files.template(format)
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/check")
def check(request: Request, file: UploadFile = File(...), options: str = Form("{}"), user=Depends(editor)):
    """What importing this file would do, with nothing written (`dictionary.check`): what was read and what
    could not be, what of it the source has, how much each scope brings in, what would be made, changed, left
    for review or left out, and under `fill` what having a model write the missing text would take
    (`gapfill.estimate_import`). `needs` lists what a person has to say about the file's columns first, and
    `blocked` why it cannot go ahead as chosen. `publish_now` says whether this person may publish at once;
    when not, the check is worked out for an import left for review, as `options.publish` shows."""
    choices, may = _choices(options), publish_now(user)
    name, data = _upload(file)

    def work():
        found = _read(name, data, choices)
        made = dictionary.plan(found, _options(choices, choices.publish == "now" and may["allowed"]))
        return {**made.report, "publish_now": may, "fill": gapfill.estimate_import(made)}
    return streaming.respond(request, work)


@router.post("/import")
def import_file(request: Request, file: UploadFile = File(...), options: str = Form("{}"), user=Depends(editor)):
    """Import the file as chosen (`dictionary.apply`): one change set, published at once with `publish: now`,
    every definition it made marked unreviewed. With `token`, nothing is written when the catalog or the source
    changed so that the import would no longer do what the check showed (409). With `fill` and an import
    published at once, a model then starts on the missing text; `fill_error` says why it could not."""
    choices = _choices(options)
    name, data = _upload(file)

    def work():
        found = _read(name, data, choices)
        chosen = _options(choices, choices.publish == "now")
        done = dictionary.apply(found, chosen, user=user["name"], role=user["role"], expected=choices.token)
        out = {key: done[key] for key in ("import", "change_set", "version", "staged", "held_change_set", "held",
                                          "nothing")}
        out["issues"] = done["report"]["issues"]
        if chosen.fill and chosen.publish:
            try:
                out["import"] = launch(gapfill.start(user["name"], user["role"], import_id=done["import"]["id"]))
            except dictionary.Refused as refused:
                out["fill_error"] = str(refused)
        return out
    return streaming.respond(request, work)


@router.get("/imports")
def list_imports(limit: int = Query(20, ge=1, le=imports.RECENT),
                 kind: Literal["dictionary", "tables", "describe"] | None = None,
                 working: bool = Query(False, description="Only those a model is at work on, or was interrupted on.")):
    """The newest imports first, each with what it made and how far a model's work on it is."""
    return {"imports": imports.working()[:limit] if working else imports.recent(limit, kind)}


@router.get("/imports/{import_id}")
def get_import(import_id: str):
    return _record(import_id)


@router.get("/imports/{import_id}/fill")
def fill_estimate(import_id: str, user=Depends(editor)):
    """What having a model write what this import's definitions still lack would take, without asking it
    anything (`gapfill.estimate_job`), and whether what it writes is published at once (`publish`)."""
    return {**gapfill.estimate_job(_record(import_id)), "publish": gapfill.may_publish(user["role"])}


@router.post("/imports/{import_id}/fill", status_code=202)
def fill(import_id: str, user=Depends(editor)):
    """Have a model write what this import's definitions still lack, where that was not chosen with the import."""
    _record(import_id)
    return launch(gapfill.start(user["name"], user["role"], import_id=import_id))


@router.post("/imports/{import_id}/stop")
def stop(import_id: str):
    """Ask a fill-in to stop. It ends after the datasets it is on, and what it wrote is kept."""
    _record(import_id)
    return imports.stop(import_id)


@router.post("/imports/{import_id}/continue", status_code=202)
def carry_on(import_id: str, user=Depends(editor)):
    """Go on with a fill-in that was stopped, reached its budget, failed or lost its worker."""
    _record(import_id)
    return launch(gapfill.resume(import_id, user["name"], user["role"]))


def _scoped(scope: Scope) -> list[dict]:
    model = store.published_model()
    domains, names = set(scope.domains), set(scope.datasets)
    return [dataset for dataset in model.datasets() if dataset["domain"] in domains or dataset["name"] in names]


@router.post("/describe/estimate")
def describe_estimate(scope: Scope, user=Depends(editor)):
    """What having a model describe these domains and datasets would take, without asking it anything, and
    whether what it writes is published at once (`publish`) or left for review."""
    datasets = _scoped(scope)
    marks = store.unreviewed("dataset", [dataset["name"] for dataset in datasets])
    return {**gapfill.estimate(datasets, marks, reviewed=True), "publish": gapfill.may_publish(user["role"])}


@router.post("/describe", status_code=202)
def describe(scope: Scope, user=Depends(editor)):
    """Have a model write the labels, descriptions, row meanings and synonyms these domains and datasets
    lack. Text for a definition a person reviewed waits as a proposal; the rest is published as the import's
    was, marked as written by a model."""
    return launch(gapfill.start(user["name"], user["role"], domains=scope.domains, datasets=scope.datasets))


# ---------------------------------------------------------------- tables picked in the Technical catalog

def _tables_now(user: dict, body: Picked) -> dict:
    """`publish_now` for these tables. A domain that is itself a draft in the change set the person works in
    has nothing published until that change set is, so its tables join it as drafts."""
    may = publish_now(user, tables=True)
    if not may["allowed"] or not body.cs_id or store.published_model().get("domain", body.domain):
        return may
    draft = store.get_model(body.cs_id).get("domain", body.domain)
    if draft is None:
        return may
    return {"allowed": False, "reason": f"{draft['label']} is still a draft in {body.cs_id}, so its tables are added "
                                        f"there as drafts. Once {body.cs_id} is published, tables can be published "
                                        f"into {draft['label']} at once."}


@tables_router.post("/check")
def check_tables(body: Picked, request: Request, user=Depends(editor)):
    """What publishing these tables as datasets would do, with nothing written (`dictionary.picked`,
    `dictionary.check`): the datasets, fields and relationships it would make under `plan`, the tables that
    have a dataset in the domain already (`skipped`) or that the source lacks (`matched.missing_tables`), and
    under `fill` what having a model write the missing text would take. `blocked` says why it cannot go ahead,
    and `publish_now` whether these tables may be published at once, which takes a person who may and a domain
    that is published; when not, the check is worked out for drafts left for review, as `options.publish`
    shows."""
    def work():
        may = _tables_now(user, body)
        found = dictionary.picked(body.tables, body.domain)
        chosen = dictionary.Options(publish=body.publish == "now" and may["allowed"], fill=body.fill)
        made = dictionary.plan(found, chosen, change_set=body.cs_id)
        return {**made.report, "publish_now": may, "fill": gapfill.estimate_import(made)}
    return streaming.respond(request, work)


@tables_router.post("")
def publish_tables(body: Picked, request: Request, user=Depends(editor)):
    """Publish these tables as datasets together (`dictionary.apply`): one change set, published at once with
    `publish: now` and every definition marked unreviewed, or left as proposals with `review`, in `cs_id`
    when that is given. `datasets` names what was made. With `token`, nothing is written when the catalog or
    the source changed so that it would no longer do what the check showed (409). With `fill` and tables
    published at once, a model then starts on the missing text; `fill_error` says why it could not."""
    def work():
        found = dictionary.picked(body.tables, body.domain)
        chosen = dictionary.Options(publish=body.publish == "now", fill=body.fill)
        done = dictionary.apply(found, chosen, user=user["name"], role=user["role"], expected=body.token,
                                change_set=body.cs_id)
        out = {key: done[key] for key in ("import", "change_set", "version", "staged", "held_change_set", "held",
                                          "nothing")}
        out["datasets"] = done["import"]["summary"]["made"]
        out["issues"] = done["report"]["issues"]
        if chosen.fill and chosen.publish and not done["nothing"]:
            try:
                out["import"] = launch(gapfill.start(user["name"], user["role"], import_id=done["import"]["id"]))
            except dictionary.Refused as refused:
                out["fill_error"] = str(refused)
        return out
    return streaming.respond(request, work)
