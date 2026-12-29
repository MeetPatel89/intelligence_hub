"""Register Microsoft ODBC Driver 18 for SQL Server, which came with the image's Python packages, and see that
it loads there.

The image takes the driver as Microsoft's own wheel of it, mssql-python-odbc, from the Python index
(ODBC_DRIVER=wheel). That wheel is made for another package to load and registers nothing, so this writes
the entry pyodbc finds the driver by, under the name Microsoft's system package gives it: a connection
string is the same as on a host where that package is installed.

Then the build stops here, and says why, when the driver or a library it is loaded with is missing. A
container would otherwise say so at someone's first request, as a file not found that is there.
"""
import configparser
import ctypes
import os
from pathlib import Path
import sys

NAME = "ODBC Driver 18 for SQL Server"
REGISTERED = Path("/etc/odbcinst.ini")  # where unixODBC keeps the drivers of a system


def registered() -> configparser.ConfigParser:
    kept = configparser.ConfigParser(interpolation=None, strict=False)
    kept.optionxform = str
    if REGISTERED.is_file():
        kept.read_string(REGISTERED.read_text())
    return kept


def from_the_index() -> Path:
    """The driver's library in Microsoft's wheel, for a Debian or Ubuntu system of this processor."""
    try:
        import mssql_python_odbc
    except ImportError as failure:
        raise SystemExit("ODBC_DRIVER=wheel, and the Python packages hold no mssql-python-odbc: the "
                         "build installs it as the app's odbc-driver extra.") from failure
    kept = Path(mssql_python_odbc.__file__).parent / "libs" / "linux" / "debian_ubuntu"
    found = sorted(kept.glob("*/lib/libmsodbcsql-18.*.so.*"))
    if len(found) != 1:
        raise SystemExit(f"mssql-python-odbc {getattr(mssql_python_odbc, '__version__', '')} keeps its files "
                         f"another way than this build knows: {len(found)} files are named "
                         f"{kept}/<processor>/lib/libmsodbcsql-18.*.so.*, and one is expected.")
    return found[0]


def register(library: Path) -> None:
    if NAME in registered():
        raise SystemExit(f"The base image registers {NAME} already. Build with ODBC_DRIVER=none to "
                         "use the driver it holds.")
    before = REGISTERED.read_text() if REGISTERED.is_file() else ""
    if before and not before.endswith("\n"):
        before += "\n"
    REGISTERED.write_text(f"{before}[{NAME}]\nDescription=Microsoft {NAME}\nDriver={library}\nUsageCount=1\n")
    REGISTERED.chmod(0o644)


def check() -> str:
    try:
        import pyodbc
    except ImportError as failure:
        raise SystemExit(f"pyodbc does not load, so no ODBC driver can: {failure}") from failure
    kept = registered()
    if NAME not in pyodbc.drivers() or NAME not in kept:
        raise SystemExit(f"{NAME} is not registered in {REGISTERED}.")
    library = kept[NAME].get("Driver", "")
    for needed in (library, "libcurl.so.4"):  # the second is loaded when the driver signs in to Entra itself
        try:
            ctypes.CDLL(needed)
        except OSError as failure:
            raise SystemExit(f"{NAME} is registered and does not load on this base image: {failure}") from failure
    return library


def main() -> None:
    chosen = os.environ.get("ODBC_DRIVER", "") or "wheel"
    if chosen == "none":
        has = f"its base image's own {NAME}" if NAME in registered() else "none"
        print(f"ODBC_DRIVER=none installed no ODBC driver. This image has {has}.", flush=True)
        return
    if chosen != "wheel":
        raise SystemExit(f"ODBC_DRIVER is {chosen!r}. Choose wheel or none.")
    register(from_the_index())
    print(f"{NAME} loads from {check()}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
