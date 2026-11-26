"""Serve a catalog workspace, sign in to Azure SQL, check a connection, or load a sample."""

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "backend"
sys.path.insert(0, str(BACKEND))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve", "load-sample", "login", "check-source"], default="serve", nargs="?")
    parser.add_argument("--device-code", action="store_true", help="Use device-code sign-in with the login command")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    from catalog_app import config, seed

    if args.command in ("login", "check-source"):
        from sqlalchemy.exc import SQLAlchemyError
        from catalog_app.sources import active_source
        try:
            if config.VENDOR != "azure-sql":
                raise ValueError("Set CATALOG_SOURCE=azure-sql in .env or the environment.")
            if args.command == "login":
                from catalog_app.azure_auth import login
                login(device_code=args.device_code)
            else:
                result = active_source().query(
                    "SELECT DB_NAME() AS database_name, USER_NAME() AS database_user, "
                    "ORIGINAL_LOGIN() AS login_name", dialect="tsql")
                print(json.dumps(result, indent=2, default=str))
        except (OSError, ValueError, SQLAlchemyError) as exc:
            parser.exit(1, f"{exc}\n")
        return

    if args.command == "load-sample":
        from sqlalchemy.exc import SQLAlchemyError
        from catalog_app.clinvar_fixture import load_sample
        from catalog_app.sources import active_source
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
    if args.reset:
        seed.reset()
    uvicorn.run("catalog_app.main:app", host="127.0.0.1", port=8000, reload=args.reload, app_dir=str(BACKEND))


if __name__ == "__main__":
    main()
