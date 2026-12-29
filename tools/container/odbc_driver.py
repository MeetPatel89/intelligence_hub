"""See that Microsoft ODBC Driver 18 for SQL Server is in the image and loads there, and register it first
when it came with the Python packages.

Microsoft's package of the driver registers it with unixODBC itself. A build that cannot reach Microsoft's
package repository takes Microsoft's own wheel of the same driver from the Python index instead
(MICROSOFT_PACKAGES=index). That wheel is made for another package to load and registers nothing, so this
writes the entry pyodbc finds the driver by, under the name the package gives it: a connection string is the
same whichever way the driver came.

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
        raise SystemExit("MICROSOFT_PACKAGES=index, and the Python packages hold no mssql-python-odbc: the "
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
        raise SystemExit(f"The base image registers {NAME} already. Build with MICROSOFT_PACKAGES=none to "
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
    chosen = os.environ.get("MICROSOFT_PACKAGES", "")
    if chosen == "none":
        has = f"its base image's own {NAME}" if NAME in registered() else "none"
        print(f"MICROSOFT_PACKAGES=none installed no ODBC driver. This image has {has}.", flush=True)
        return
    if chosen == "index":
        register(from_the_index())
    print(f"{NAME} loads from {check()}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
