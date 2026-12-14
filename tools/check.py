"""Run workspace lint, architecture checks and each distribution's tests on this Python version."""

import ast
import os
from pathlib import Path
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parent.parent


def read_toml(path):
    with path.open("rb") as stream:
        return tomllib.load(stream)


def run(*args, env=None):
    print("+", *(f"{k}={v}" for k, v in (env or {}).items()), " ".join(args), flush=True)
    subprocess.run(args, cwd=ROOT, check=True, env=dict(os.environ, **(env or {})))


def check_core():
    package = ROOT / "packages/ihub-core"
    if read_toml(package / "pyproject.toml")["project"]["dependencies"]:
        raise ValueError("ihub-core must have no runtime dependencies")
    allowed = sys.stdlib_module_names | {"ihub_core"}
    for path in (package / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            else:
                continue
            if any(name.split(".")[0] not in allowed for name in names):
                raise ValueError(f"{path.relative_to(ROOT)}:{node.lineno} imports outside the standard library")


def main():
    config = read_toml(ROOT / "pyproject.toml")
    lock = read_toml(ROOT / "uv.lock")
    pytest = next(p["version"] for p in lock["package"] if p["name"] == "pytest")
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    uv = ("uv", "run", "--python", python, "--frozen")
    run("uv", "lock", "--check")
    run(*uv, "--all-packages", "ruff", "check", ".")
    check_core()
    run(*uv, "--all-packages", "lint-imports", "--no-cache")
    for pattern in config["tool"]["uv"]["workspace"]["members"]:
        for member in sorted(ROOT.glob(pattern)):
            project = read_toml(member / "pyproject.toml")["project"]
            if project["version"] != config["project"]["version"]:
                raise ValueError(f"{project['name']} version differs from the workspace")
            isolated = (*uv, "--isolated", "--no-editable", "--no-dev", "--package", project["name"],
                        "--with", f"pytest=={pytest}")
            tests = ("python", "-m", "pytest", "-q", str(member.relative_to(ROOT) / "tests"))
            run(*isolated, *tests)
            if project["name"] in ("ihub-vectorstore", "ihub-retrieval"):
                run(*isolated, "--extra", "numpy", *tests)
    # The isolated passes run the scale checks on a 1,200-table schema; the full suite on the reference one.
    run(*uv, "--all-packages", "--all-extras", "python", "-m", "pytest", "-q", env={"IHUB_SCALE": "reference"})


if __name__ == "__main__":
    main()
