"""Serve a catalog workspace, work with a catalog directory, sign in to Azure SQL, or load a sample.

The server listens on this machine only unless it is told otherwise, as it must be inside a container:

    catalog serve                       http://127.0.0.1:8000
    catalog serve --host 0.0.0.0        every interface, for a container that publishes the port itself

Catalog directories hold one YAML file per semantic object, so a catalog can live in git:

    catalog export ./catalog            write the published model (or --cs ID) as files
    catalog validate ./catalog          check files without a database or source connection
    catalog diff ./catalog              show what the files would change
    catalog apply ./catalog             turn the files into proposals in a change set for review

Apache Ossie documents (one semantic model per domain) move a domain to and from other Ossie tools:

    catalog ossie export --domain D     print the domain as a strict Ossie document (or --out FILE)
    catalog ossie export --out DIR      write every domain as DIR/<domain>.ossie.yaml
    catalog ossie import FILE           turn an Ossie document into proposals in a change set

`catalog migrate` upgrades a catalog database written in an older object format (it copies the file first).

The app keeps its catalog, runs and conversations in SQLite files, or in the PostgreSQL or Azure SQL database
that `CATALOG_STORE` names:

    catalog store init                  create what the configured store lacks
    catalog store check                 connect and report what each store holds
    catalog store copy --from DIR       copy a data directory's SQLite stores into the configured store

A data dictionary (CSV, Excel or JSON: one row per table and column, with its domain, label and
description) starts a catalog without building each dataset by hand:

    catalog dictionary template         write a filled template to start from (--format csv|xlsx|json)
    catalog dictionary check FILE       show what importing it would do; writes nothing
    catalog dictionary import FILE      import it: published at once and marked unreviewed, or --review
    catalog dictionary imports          what was imported, and how far a model's work on each is

The server keeps the search index current by itself. These commands work beside a running server:

    catalog index status                how much of the catalog is indexed (embeds nothing)
    catalog index rebuild               embed what is missing and remove unused vectors
    catalog index reset                 delete the index, then rebuild it (--no-rebuild only deletes)
"""

import argparse
import ipaddress
import json
import os
import sys


def check_source(source, *, discover: bool = False) -> dict:
    """Who the connection is (the database, user and login on Azure SQL; the file on SQLite), how large the
    schema is, and how far the saved snapshot is read. With `discover`, also time a full read of the schema into
    memory, printing progress to stderr; the saved snapshot is left as it is."""
    if source.vendor == "azure-sql":
        from ihub_semantic import azure_auth
        result = source.query("SELECT DB_NAME() AS database_name, USER_NAME() AS database_user, "
                              "ORIGINAL_LOGIN() AS login_name", dialect="tsql")
        # How the app signed in: the mode, the identity and a certificate's thumbprint and expiry. No secret.
        result["sign_in"] = azure_auth.describe()
    else:
        result = {"columns": ["path"], "rows": [[str(source.path)]], "truncated": False}
    result.update(scale=source.scale(), discovery=source.discovery_status())
    if discover:
        def progress(state):
            print(f"read {state.get('done', 0):,} of {state.get('total', 0):,} tables", file=sys.stderr, flush=True)
        result["timed_discovery"] = source.time_discovery(progress)
    return result


def _check_sign_in() -> None:
    """Before serving: settings of an unattended sign-in that can never work stop the server here, named, and a
    certificate near its expiry is announced. Nothing is asked of Microsoft Entra or of a database."""
    from ihub_semantic import azure_auth, config, storage
    modes = {azure_auth.mode()} if config.VENDOR == "azure-sql" else set()
    kept = storage.settings()
    if kept.kind == "azure-sql":
        modes.add(kept.azure_auth)
    for auth in sorted(modes & set(azure_auth.UNATTENDED)):
        azure_auth.credential(auth)
        warning = azure_auth.expiry_warning(auth)
        if warning:
            print(warning, file=sys.stderr, flush=True)


def _loopback(host: str) -> bool:
    """Whether an address to listen on is reachable from this machine only."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="Reseed the catalog before serving")
    parser.add_argument("--reset-store", metavar="SCHEMA", default=None,
                        help="With --reset on PostgreSQL or Azure SQL: the schema to empty, named to confirm")
    parser.add_argument("--reload", action="store_true", help="Reload the server when code changes")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default 127.0.0.1, this machine only; 0.0.0.0 inside a container)")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default 8000)")
    sub = parser.add_subparsers(dest="command", metavar="command")

    serve = sub.add_parser("serve", help="Run the API and UI (the default)")
    serve.add_argument("--reset", action="store_true", default=argparse.SUPPRESS, help="Reseed the catalog first")
    serve.add_argument("--reset-store", metavar="SCHEMA", default=argparse.SUPPRESS,
                       help="With --reset on PostgreSQL or Azure SQL: the schema to empty, named to confirm")
    serve.add_argument("--reload", action="store_true", default=argparse.SUPPRESS, help="Reload on code changes")
    serve.add_argument("--host", default=argparse.SUPPRESS,
                       help="Address to listen on (default 127.0.0.1, this machine only; 0.0.0.0 inside a container)")
    serve.add_argument("--port", type=int, default=argparse.SUPPRESS, help="Port to listen on (default 8000)")
    sub.add_parser("load-sample", help="Load the ClinVar sample into the configured source")
    login = sub.add_parser("login", help="Sign in to Azure SQL")
    login.add_argument("--device-code", action="store_true", help="Use device-code sign-in")
    sub.add_parser("copilot-key", help="Print a new key for COPILOT_TOKEN_KEY, which encrypts the GitHub tokens "
                                       "people connect")
    check = sub.add_parser("check-source", help="Check the source connection and how large its schema is")
    check.add_argument("--discover", action="store_true",
                       help="Also read the whole schema into memory and report how long it took")
    migrate = sub.add_parser("migrate", help="Upgrade a catalog database stored in an older object format")
    migrate.add_argument("--no-backup", action="store_true", help="Do not copy the database file first")
    migrate.add_argument("--dry-run", action="store_true", help="Print the report without changing the database")

    export = sub.add_parser("export", help="Write the catalog as one YAML file per object")
    export.add_argument("directory")
    export.add_argument("--cs", help="Export the draft of this change set instead of the published model")
    export.add_argument("--prune", action="store_true", help="Remove files for objects that no longer exist")

    validate = sub.add_parser("validate", help="Check a catalog directory")
    validate.add_argument("directory")
    validate.add_argument("--physical", action="store_true",
                          help="Also check tables and columns against the configured source")

    diff = sub.add_parser("diff", help="Show what a catalog directory would change")
    diff.add_argument("directory")
    diff.add_argument("--cs", help="Compare with the draft of this change set")
    diff.add_argument("--prune", action="store_true", help="Treat objects missing from the files as deleted")
    diff.add_argument("--exit-code", action="store_true", help="Exit with status 1 when there are changes")

    apply = sub.add_parser("apply", help="Turn a catalog directory into proposals in a change set")
    apply.add_argument("directory")
    apply.add_argument("--cs", help="Add the proposals to this open change set")
    apply.add_argument("--title", help="Title of the new change set")
    apply.add_argument("--author", default="cli", help="Author recorded on the proposals")
    apply.add_argument("--prune", action="store_true", help="Propose deleting objects missing from the files")
    ossie = sub.add_parser("ossie", help="Export or import Apache Ossie semantic models").add_subparsers(
        dest="ossie_command", metavar="action", required=True)
    oexport = ossie.add_parser("export", help="Write domains as strict Apache Ossie documents")
    oexport.add_argument("--domain", help="Export one domain (default: every domain)")
    oexport.add_argument("--out", help="File for one domain, or directory for all; one domain prints to stdout")
    oexport.add_argument("--cs", help="Export the draft of this change set instead of the published model")
    oimport = ossie.add_parser("import", help="Turn an Apache Ossie document into proposals in a change set")
    oimport.add_argument("file")
    oimport.add_argument("--cs", help="Add the proposals to this open change set")
    oimport.add_argument("--title", help="Title of the new change set")
    oimport.add_argument("--author", default="cli", help="Author recorded on the proposals")
    oimport.add_argument("--dry-run", action="store_true", help="Show what would change without proposing")
    words = sub.add_parser("dictionary", help="Start a catalog from a data dictionary file").add_subparsers(
        dest="dictionary_command", metavar="action", required=True)
    dtemplate = words.add_parser("template", help="Write a filled data dictionary to start from")
    dtemplate.add_argument("--format", choices=["csv", "xlsx", "json"], default="xlsx")
    dtemplate.add_argument("--out", help="File to write (default: data-dictionary-template.<format>)")
    for action, text in (("check", "Show what importing a data dictionary would do, and write nothing"),
                         ("import", "Import a data dictionary: publish it at once, or leave it for review")):
        one = words.add_parser(action, help=text)
        one.add_argument("file")
        one.add_argument("--scope", choices=["dictionary", "everything"], default="dictionary",
                         help="How much comes in: what the file describes (the default), or every table and "
                              "column the source connection can read")
        one.add_argument("--domain", action="append", metavar="NAME",
                         help="Bring in only this domain of the file (repeat for several)")
        one.add_argument("--rest-domain", metavar="NAME",
                         help="With --scope everything: the domain of the tables the file does not describe")
        one.add_argument("--default-domain", metavar="NAME", help="The domain of rows that name none")
        one.add_argument("--review", action="store_true",
                         help="Leave proposals in a change set instead of publishing at once")
        one.add_argument("--restore", action="store_true",
                         help="Bring back what the file describes and someone removed from the catalog")
        one.add_argument("--json", action="store_true", help="Print the whole check report as JSON")
        if action == "import":
            one.add_argument("--user", default="cli", help="Who is recorded as importing")
            one.add_argument("--role", default="developer", choices=["business_owner", "developer", "reviewer"],
                             help="Their role: publishing at once is for developers and reviewers")
            one.add_argument("--fill", action="store_true",
                             help="Afterwards have the configured chat model write the text that is missing. "
                                  "This spends model tokens, within DESCRIBING_MAX_MODEL_CALLS")
    words.add_parser("imports", help="List what was imported and how far a model's work on each is")
    index = sub.add_parser("index", help="Check, rebuild or reset the catalog's search index").add_subparsers(
        dest="index_command", metavar="action", required=True)
    index.add_parser("status", help="Show how much of the catalog is indexed, without writing or embedding anything")
    index.add_parser("rebuild", help="Index the words and embed the texts that are missing, and remove what nothing uses")
    ireset = index.add_parser("reset", help="Delete the search index, then rebuild it")
    ireset.add_argument("--no-rebuild", action="store_true", help="Only delete the index")
    kept = sub.add_parser("store", help="Create, check or fill the store the app keeps its own state in").add_subparsers(
        dest="store_command", metavar="action", required=True)
    kept.add_parser("init", help="Create the tables the configured store lacks; safe to repeat")
    kept.add_parser("check", help="Connect to the configured store and report what each store holds")
    scopy = kept.add_parser("copy", help="Copy a data directory's SQLite stores into the configured store")
    scopy.add_argument("--from", dest="source", required=True, metavar="DIRECTORY",
                       help="The data directory that holds catalog.db, such as data/blank")
    scopy.add_argument("--stores", default="catalog,runs,conversations,snapshot",
                       help="Which stores to copy, separated by commas (default: all four)")
    return parser


def _store_command(args, parser):
    from sqlalchemy.exc import SQLAlchemyError
    from ihub_semantic import store_admin

    try:
        if args.store_command == "copy":
            report = store_admin.copy(args.source, tuple(name.strip() for name in args.stores.split(",") if name.strip()))
        else:
            report = store_admin.init() if args.store_command == "init" else store_admin.check()
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    except SQLAlchemyError as exc:
        # The driver's own message, which names the server and the failure and never the connection string.
        reason = str(getattr(exc, "orig", None) or exc).strip().splitlines()[0][:400]
        parser.exit(1, f"The store could not be reached or written: {reason}\n")
    print(json.dumps(report, indent=2))
    if report.get("problems"):
        parser.exit(1)


def _index_command(args, parser):
    import shutil
    import time
    from ihub_semantic import config, indexing, seed
    from ihub_semantic.storage import fulltext
    from .wiring import open_services

    seed.ensure_seeded()
    directory = config.DATA_DIR / "vectors"
    if args.index_command == "reset":
        removed = directory.exists()
        shutil.rmtree(directory, ignore_errors=True)
        fulltext.clear()  # the word index, wherever the store keeps it
        print(json.dumps({"removed": str(directory) if removed else None, "words": "cleared"}), flush=True)
        if args.no_rebuild:
            return
    shown = [0.0]

    def progress(counts):
        if time.monotonic() - shown[0] >= 2:
            shown[0] = time.monotonic()
            print(f"Embedded {counts['indexed']} of {counts['documents']}", file=sys.stderr, flush=True)

    try:
        with open_services() as services:
            if services.embedder is None:
                print("No embedding model is configured (IHUB_EMBEDDING_MODEL): indexing words only.",
                      file=sys.stderr, flush=True)
            if args.index_command == "status":
                print(json.dumps(indexing.status(), indent=2))
            else:
                print(json.dumps(indexing.sync(on_progress=progress), indent=2))
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")


def _ossie_command(args, parser):
    from pathlib import Path
    from ihub_semantic import config, files, ossie, seed, store
    from ihub_semantic.yaml_io import ParseIssue

    seed.ensure_seeded()
    if args.ossie_command == "export":
        model = store.get_model(args.cs)
        domains = [args.domain] if args.domain else sorted(model.elements["domain"])
        out = Path(args.out) if args.out else None
        if out and not args.domain:
            out.mkdir(parents=True, exist_ok=True)
        for name in domains:
            try:
                doc, report = ossie.export_domain(model, name)
            except ValueError as e:
                if args.domain:
                    parser.exit(1, f"{e}\n")
                print(f"skipped {name}: {e}", file=sys.stderr)
                continue
            text = ossie.dump(doc)
            if out is None:
                sys.stdout.write(text)
            else:
                (out / f"{name}.ossie.yaml" if not args.domain else out).write_text(text)
            print(json.dumps({"domain": name, **report}), file=sys.stderr)
        return
    path = Path(args.file)
    try:
        dialect = "sqlite"
        try:
            from ihub_semantic.sources import active_source
            dialect = active_source().dialect
        except Exception:  # no configured source: SQL in an imported dataset source is read as SQLite
            pass
        docs, report = ossie.import_document(ossie.read(path.read_text(), path.name), connection=config.CONNECTION,
                                             dialect=dialect, filename=path.name)
    except ParseIssue as e:
        _print_issues(e.errors)
        parser.exit(1)
    planned = files.plan_apply(docs, store.get_model(args.cs))
    for line in report["defaults"] + report["dropped"]:
        print(line, file=sys.stderr)
    if args.dry_run or not planned:
        for p in planned:
            print(f"{p['action']:<7} {p['kind']}:{p['id']}")
        return
    cs_id = args.cs or store.create_change_set(args.title or f"Import {path.name} (Apache Ossie)", args.author)["id"]
    created, conflicts = files.propose(docs, cs_id, args.author, "files")
    print(json.dumps({"change_set_id": cs_id, "proposals": len(created), "conflicts": len(conflicts)}))


def _dictionary_report(report: dict) -> str:
    """What a check found, in a few lines for a terminal."""
    def count(n, one, many=None):
        return f"{n:,} {one if n == 1 else many or one + 's'}"
    found, source = report["found"], report.get("matched")
    lines = [f"{report['file']['title']}: {count(report['file']['rows'], 'row')} in "
             f"{count(len(report['file']['sheets']), 'sheet')}",
             "Describes  " + ", ".join([
                 count(found["domains"], "domain"), count(found["tables"], "table"), count(found["columns"], "column"),
                 count(found["queries"], "query example"), count(found["relationships"], "relationship")])]
    lines += [f"Needs      {need['message']}" for need in report["needs"]]
    if source:
        lines.append(f"In source  {source['tables']:,} of {count(source['of'], 'table')}, "
                     f"{source['columns']:,} of {count(source['columns_of'], 'column')}")
    for scope, label in (("dictionary", "only what the file describes"), ("everything", "everything the connection sees")):
        one = (report.get("scopes") or {}).get(scope)
        if one:
            chosen = "*" if report["options"]["scope"] == scope else " "
            over = f", over the limit of {report['limit']:,}" if one["over_limit"] else ""
            lines.append(f"Scope {chosen}    {label}: {count(one['datasets'], 'new dataset')}, "
                         f"{count(one['fields'], 'new field')}; the catalog would hold "
                         f"{count(one['catalog_datasets'], 'dataset')}{over}")
    plan = report.get("plan")
    if plan and plan["nothing"]:
        lines.append("Nothing to do: the catalog already holds what this file describes.")
    elif plan:
        def kinds(counts):
            order = ("domain", "dataset", "field", "relationship", "verified_query")
            # A query example is stored as a verified query that nothing runs: say what it is, not its kind.
            named = {"verified_query": ("query example kept as evidence", "query examples kept as evidence")}
            return ", ".join(count(counts[kind], *named.get(kind, (kind.replace("_", " "),)))
                             for kind in sorted(counts, key=lambda kind: order.index(kind) if kind in order else len(order)))
        made, changed = kinds(plan["create"]) or "nothing", kinds(plan["update"])
        lines.append(f"Would add  {made}" + (f"; change {changed}" if changed else ""))
        lines.append(f"           {count(plan['unreviewed'], 'definition')} published at once and marked unreviewed"
                     if report["options"]["publish"] else "           left as proposals in a change set for review")
        if plan["held"]["count"]:
            lines.append(f"Held       {count(plan['held']['count'], 'difference')} to definitions people reviewed, "
                         "left for them")
        if plan["removed"]["count"]:
            lines.append(f"Left out   {count(plan['removed']['count'], 'definition')} someone removed "
                         "(--restore brings them back)")
    issues = report["issues"]
    lines.append(f"Problems   {count(issues['errors'], 'error')}, {count(issues['warnings'], 'warning')}")
    lines += [f"  {issue['level']:<8} {issue['where'] + ': ' if issue['where'] else ''}{issue['message']}"
              for issue in issues["items"][:20]]
    if report["blocked"]:
        lines.append(f"Blocked    {report['blocked']}")
    return "\n".join(lines)


def _dictionary_command(args, parser):
    from pathlib import Path
    from . import dictionary_files

    if args.dictionary_command == "template":
        name, _, content = dictionary_files.template(args.format)
        path = Path(args.out or name)
        path.write_bytes(content)
        print(path)
        return
    from sqlalchemy.exc import SQLAlchemyError
    from ihub_semantic import dictionary, imports, seed, store
    from ihub_semantic.extract import slug
    from ihub_semantic.sources import SourceTimeout, active_source

    seed.ensure_seeded()
    if args.dictionary_command == "imports":
        for record in imports.recent(50):
            made = f"v{record['version']}" if record["version"] else record["change_set_id"] or "nothing written"
            fill = record["fill"] or {}
            work = f"  fill-in {record['fill_state']}, {fill.get('written', 0):,} texts written" if record["fill_state"] else ""
            print(f"{record['id']}  {record['created_at'][:19]}  {record['kind']:<10}  {made:<16}  "
                  f"{record['created_by']}  {record['title']}{work}")
        return
    path = Path(args.file)
    try:
        options = dictionary.Options(
            scope=args.scope, domains=tuple(slug(name) for name in args.domain) if args.domain else None,
            rest_domain=args.rest_domain or dictionary.REST_DOMAIN, publish=not args.review, restore=args.restore,
            fill=getattr(args, "fill", False))
        with path.open("rb") as file, dictionary_files.opened(path.name, file) as sheets:
            found = dictionary.read(sheets, title=path.name, default_domain=args.default_domain)

        def progress(state):
            print(f"read {state.get('done', 0):,} of {state.get('total', 0):,} tables", file=sys.stderr, flush=True)
        source = active_source()
        if source.discovery_status()["state"] in ("empty", "error"):
            # Nothing is saved of this source's schema yet, which a file is matched to: read it here, once.
            source.refresh(progress)
        made = dictionary.plan(found, options)
        if (made.report["source"] or {}).get("state") == "reading":  # a first read that began meanwhile
            source.refresh(progress)
            made = dictionary.plan(found, options)
        if args.dictionary_command == "check" or made.blocked:
            print(json.dumps(made.report, indent=2, default=str) if args.json else _dictionary_report(made.report))
            parser.exit(1 if made.blocked else 0)
        done = dictionary.apply(found, options, user=args.user, role=args.role, expected=made.token)
    except (OSError, ValueError, store.PermissionDenied, SQLAlchemyError, SourceTimeout) as exc:
        parser.exit(1, f"{exc}\n")
    record = done["import"]
    out = {"import": record["id"], "change_set": done["change_set"], "version": done["version"],
           "proposals": done["staged"], "held_change_set": done["held_change_set"], "held": done["held"],
           "unreviewed": record["summary"]["unreviewed"] if done["version"] else 0}
    if options.fill and options.publish:
        from ihub_semantic import gapfill
        from .wiring import open_services
        try:
            with open_services():
                gapfill.work(gapfill.start(args.user, args.role, import_id=record["id"])["id"])
        except ValueError as exc:  # no chat model, or a cost limit on a model without a price
            out["fill"] = {"state": "refused", "reason": str(exc)}
        else:
            record = imports.get(record["id"])
            out["fill"] = {"state": record["fill_state"], **{key: record["fill"].get(key) for key in (
                "written", "waiting", "unknown", "discarded", "failed", "calls", "tokens", "cost_micro_usd", "left",
                "reason")}}
    print(json.dumps(out, indent=2))


def _print_issues(errors):
    for e in errors:
        where = ":".join(str(x) for x in (e.get("file") or e.get("element"), e.get("line")) if x)
        print(f"{where}: {e['message']}" if where else e["message"], file=sys.stderr)


def _files_command(args, parser):
    from ihub_semantic import files, seed, store
    from ihub_semantic.describe import describe_change
    from ihub_semantic.yaml_io import ParseIssue

    if args.command == "validate":
        from ihub_semantic.validation import validate_structure
        try:
            docs = files.read_tree(args.directory)
        except ParseIssue as e:
            _print_issues(e.errors)
            parser.exit(1)
        issues = validate_structure(files.model_from(docs), physical=args.physical)
        for i in issues:
            print(f"{i['level']}: {i['element']}: {i['message']}", file=sys.stderr)
        errors = [i for i in issues if i["level"] == "error"]
        print(f"{len(docs)} objects, {len(errors)} errors, {len(issues) - len(errors)} warnings")
        parser.exit(1 if errors else 0)

    seed.ensure_seeded()
    if args.command == "export":
        out = files.write_tree(store.get_model(args.cs), args.directory, prune=args.prune)
        print(json.dumps({k: len(v) for k, v in out.items()}))
        return
    try:
        if args.command == "diff":
            model = store.get_model(args.cs)
            planned = files.plan_apply(files.read_tree(args.directory), model, prune=args.prune)
            for p in planned:
                print(f"{p['action']:<7} {p['kind']}:{p['id']}")
                before = model.get(p["kind"], p["id"])
                for ch in p["changes"] if p["action"] == "update" else []:
                    print(f"        {describe_change(p['kind'], before, None, ch)}")
            parser.exit(1 if planned and args.exit_code else 0)
        result = files.apply(args.directory, args.author, cs_id=args.cs, title=args.title, prune=args.prune)
    except ParseIssue as e:
        _print_issues(e.errors)
        parser.exit(1)
    print(json.dumps({"change_set_id": result["change_set_id"], "proposals": len(result["proposals"]),
                      "conflicts": len(result["conflicts"])}))


def main():
    parser = _parser()
    args = parser.parse_args()
    command = args.command or "serve"
    if command in ("export", "validate", "diff", "apply"):
        return _files_command(args, parser)
    if command == "ossie":
        return _ossie_command(args, parser)
    if command == "index":
        return _index_command(args, parser)
    if command == "store":
        return _store_command(args, parser)
    if command == "dictionary":
        return _dictionary_command(args, parser)
    if command == "copilot-key":
        from cryptography.fernet import Fernet
        print(Fernet.generate_key().decode())
        return
    from ihub_semantic import config, seed, storage

    if command == "migrate":
        from ihub_semantic.migrate import NotSqlite, migrate
        from ihub_semantic.db import CATALOG_DB, catalog_database
        try:
            if catalog_database().dialect == "sqlite" and not CATALOG_DB.exists():
                parser.exit(1, f"No catalog database at {CATALOG_DB}\n")
            print(json.dumps(migrate(backup=not args.no_backup, dry_run=args.dry_run), indent=2))
        except NotSqlite as exc:
            parser.exit(1, f"{exc}\n")
        return

    if command == "login":
        from sqlalchemy.exc import SQLAlchemyError
        try:
            if config.VENDOR != "azure-sql":
                raise ValueError("Set CATALOG_SOURCE=azure-sql in .env or the environment.")
            from ihub_semantic.azure_auth import UNATTENDED, login
            login(device_code=args.device_code)
            auth = os.environ.get("CATALOG_AZURE_AUTH", "cli")
            if auth in UNATTENDED:
                print(f"Microsoft Entra gave the {auth.replace('-', ' ')} a token for Azure SQL. "
                      "Run catalog check-source to see what the database grants it.")
        except (OSError, ValueError, SQLAlchemyError) as exc:
            parser.exit(1, f"{exc}\n")
        return

    if command == "check-source":
        from sqlalchemy.exc import SQLAlchemyError
        from ihub_semantic.sources import SourceTimeout, active_source
        try:
            print(json.dumps(check_source(active_source(), discover=args.discover), indent=2, default=str))
        except (OSError, ValueError, SQLAlchemyError, SourceTimeout) as exc:
            parser.exit(1, f"{exc}\n")
        return

    if command == "load-sample":
        from sqlalchemy.exc import SQLAlchemyError
        from ihub_semantic.clinvar_fixture import load_sample
        from ihub_semantic.sources import active_source
        if config.PROFILE != "clinvar":
            parser.error("Select the public sample with CATALOG_PROFILE=clinvar.")
        try:
            print(json.dumps(load_sample(active_source()), indent=2))
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        except SQLAlchemyError as exc:
            parser.exit(1, f"Could not load the ClinVar snapshot: {getattr(exc, 'orig', exc)}\n")
        return
    import uvicorn
    try:
        _check_sign_in()
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    if args.reset:
        # Typed by an operator: a real workspace is reset too, after its SQLite files are copied aside.
        try:
            seed.reset(operator=True, schema=args.reset_store)
        except storage.NotDisposable as exc:
            parser.exit(1, f"{exc}\n")
    if not _loopback(args.host) and os.environ.get("CATALOG_IDENTITY_MODE", "demo") == "demo":
        # Persona sign-in trusts whoever sends a request. On this machine only that is the person at it.
        print(f"Listening on {args.host} with persona sign-in (CATALOG_IDENTITY_MODE=demo): anyone who can reach "
              f"port {args.port} can act in any role. Publish the port to this machine only, or put an "
              "authenticating gateway in front and set CATALOG_IDENTITY_MODE=trusted_proxy.", file=sys.stderr, flush=True)
    uvicorn.run("catalog_api.app:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()
