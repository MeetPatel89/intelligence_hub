"""Build the catalog application's image, with Docker or Podman.

    uv run tools/image.py                          build ihub-catalog:local from this checkout
    uv run tools/image.py --tag ihub-catalog:1.4
    uv run tools/image.py --print                  show the build command and stop

The image is labelled with the commit it was built from, with "-dirty" added when a file the build reads
differs from that commit. Provider plug-ins of this machine's own, in the plugins folder, are installed in
the image too and are no part of that commit: git ignores them, and the build says which it found.

The Dockerfile says what the image is built from and never where that is fetched: with nothing said, every
tool fetches from its own public source. What differs on one machine is said in one file on that machine,
.env.build in the checkout, which git ignores and no build is sent. It holds NAME=value lines, and only the
ones that differ there (.env.build.example lists every name with its public default):

    CONTAINER_ENGINE=podman
    PYTHON_IMAGE=registry.example.test/library/python:3.14-slim
    UV_FROM=base
    PYTHON_INDEX=https://packages.example.test/pypi/simple
    IHUB_BUILD_SECRETS=netrc=~/.netrc npmrc=~/.npmrc ca=~/ca.pem

CONTAINER_ENGINE is docker or podman; without it, whichever of the two is installed. The other names are
the Dockerfile's build arguments: an image the build starts from, named whole as this machine's registry
holds it, a choice between two ways to build, or a source the build downloads from. The Dockerfile says
what an image must hold, and a build stops with the reason when it holds something else. A source other
than a registry, an index or Debian's packages may be "none": the image is built without that part, and the
build says what it is without. IHUB_BUILD_SECRETS
lists files the build reads and does not keep: npmrc (an .npmrc for the npm registry), netrc ("machine <host>
login <user> password <token>" lines for the Python index, the package repositories, the tokenizer source,
the model source and the Copilot runtime source), ca (a PEM bundle of every authority the build should
trust) and apt (a file of package sources, where system packages come from a repository of this machine's
own). An address never carries a user name or a token: build arguments stay readable in the image.

Where there is no checkout to keep the file in, as in a pipeline, IHUB_BUILD_SOURCES names it. --sources
names another file for one run, and --secret gives one secret for one run. CONTAINER_ENGINE and
IHUB_BUILD_SECRETS in the environment take the place of the file's lines of those names.

On Windows, Podman's client cannot send a secret file to a build. A build that has secrets is run inside
the Podman machine instead (podman machine ssh), which sees the drives of Windows under /mnt: the checkout
and the secret files are named there as the machine reads them. DOCKER_BUILDKIT is set to 1 for Docker
unless the environment already says otherwise.
"""
import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MACHINE = ".env.build"          # what differs on this machine, when anything does
EXAMPLE = ".env.build.example"  # every name a machine's file may hold, with its public default
IMAGE = "ihub-catalog:local"
ENGINES = ("docker", "podman")
SECRETS = ("npmrc", "netrc", "ca", "apt")
LABELS = ("REVISION", "VERSION", "CREATED")        # build arguments this script fills in itself
OWN = ("CONTAINER_ENGINE", "IHUB_BUILD_SECRETS")   # lines for this script and the checks, not for the build
IMAGES = ("PYTHON_IMAGE", "NODE_IMAGE", "UV_IMAGE")   # build arguments that each name an image, whole
CHOICES = {"UV_FROM": ("image", "base")}              # build arguments that choose a way, and name no place
# What a source may be in place of an address: another place the build knows, or nothing at all.
WORDS = {"MICROSOFT_PACKAGES": ("index", "none"), "TOKENIZER_SOURCE": ("none",), "MODEL_SOURCE": ("none",),
         "COPILOT_RUNTIME_SOURCE": ("none",)}
# What an image is built without where a source is "none", and what that means for whoever runs it.
WITHOUT = {"MICROSOFT_PACKAGES": "the ODBC driver: it reaches no Azure SQL or SQL Server",
           "TOKENIZER_SOURCE": "tokenizer files: token counts are estimates",
           "MODEL_SOURCE": "an embedding model: fastembed:default finds no files in it",
           "COPILOT_RUNTIME_SOURCE": "the Copilot runtime: nobody is offered their own Copilot"}
# Everything the build reads; .dockerignore lets nothing else in. A change under these is a different image.
CONTEXT = ("Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "packages", "apps", "plugins",
           "tools/container")
PLUGINS = "plugins"  # provider plug-ins of this machine's own, which git ignores and a build installs


def arguments() -> dict[str, str]:
    """The build arguments a machine may set, each with the Dockerfile's default: the public name of an
    image, the usual one of two ways, or nothing where a tool has a public source of its own."""
    declared = re.findall(r"^ARG (\w+)(?:=(\S*))?$", (ROOT / "Dockerfile").read_text(), re.M)
    return {name: default for name, default in declared if name not in LABELS}


def read(path: Path) -> dict[str, str]:
    """The NAME=value lines of a machine's file. A value may stand in quotes, as it may in a compose file's."""
    values = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, equals, value = (part.strip() for part in line.partition("="))
        if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1].strip()
        if not equals or not name.isidentifier() or not value:
            raise SystemExit(f"{path}:{number}: expected NAME=value, read {line!r}.")
        values[name] = value
    return values


def machine(given: Path | None = None) -> dict[str, str]:
    """What this machine says about its builds: the lines of the file named, else of the one IHUB_BUILD_SOURCES
    names, else of .env.build in the checkout. A machine with no such file says nothing."""
    path = given
    if path is None and os.environ.get("IHUB_BUILD_SOURCES", "").strip():
        path = Path(os.environ["IHUB_BUILD_SOURCES"].strip()).expanduser()
    if path is None:
        path = ROOT / MACHINE
        if not path.is_file():
            return {}
    elif not path.is_file():
        raise SystemExit(f"{path} is not a file.")
    lines, known = read(path), arguments()
    if unknown := sorted(set(lines) - set(known) - set(OWN)):
        raise SystemExit(f"{path} sets {', '.join(unknown)}, which no build reads. "
                         f"A build reads: {', '.join([*known, *OWN])}.")
    for name in sorted(set(lines) & set(known)):
        value = lines[name]
        if len(value.split()) != 1:
            raise SystemExit(f"{path}: {name} is {value!r}. A value has no spaces, and a comment has a line "
                             "of its own.")
        if name in CHOICES:
            if value not in CHOICES[name]:
                raise SystemExit(f"{path}: {name} is {value!r}. Choose {' or '.join(CHOICES[name])}.")
            continue
        if value in WORDS.get(name, ()):
            continue
        if "@" in urlsplit(value if "://" in value else f"//{value}").netloc:
            raise SystemExit(f"{path}: {name} carries a user name or a token. Build arguments stay readable in "
                             "the image: give credentials as a secret, netrc=FILE or npmrc=FILE.")
        if name in IMAGES:
            if missing := unnamed(value):
                raise SystemExit(f"{path}: {name} is {value!r}, which names no {missing}. Name the image whole, "
                                 f"as your registry holds it: {known[name]} is the public one.")
        elif urlsplit(value).scheme not in ("http", "https"):
            words = "".join(f", or {word}" for word in WORDS.get(name, ()))
            raise SystemExit(f"{path}: {name} is {value!r}. Give an address that starts with https:// or "
                             f"http://{words}.")
    if lines.get("UV_FROM") == "base" and "UV_IMAGE" in lines:
        raise SystemExit(f"{path}: UV_FROM=base takes uv from PYTHON_IMAGE or from the Python index, and UV_IMAGE "
                         "is then never pulled. Keep one of the two lines.")
    return lines


def unnamed(reference: str) -> str | None:
    """What the name of an image leaves out, when it leaves something out: its registry, which Podman does not
    guess, or the tag or digest it is pulled by, without which it is another image tomorrow."""
    registry, slash, rest = reference.partition("/")
    if not slash or not ("." in registry or ":" in registry or registry == "localhost"):
        return "registry"
    last = rest.rsplit("/", 1)[-1]
    return None if "@" in last or last.partition(":")[2] else "tag or digest"


def engine(given: Path | None = None) -> str:
    """The program that builds and runs containers here: the one CONTAINER_ENGINE names, in the environment or
    in this machine's file, else the one installed."""
    chosen = os.environ.get("CONTAINER_ENGINE", "").strip() or machine(given).get("CONTAINER_ENGINE", "")
    if chosen and chosen not in ENGINES:
        raise SystemExit(f"CONTAINER_ENGINE is {chosen!r}. Choose docker or podman.")
    for name in ([chosen] if chosen else ENGINES):
        if shutil.which(name):
            return name
    raise SystemExit(f"{chosen} is not installed." if chosen else
                     "Neither docker nor podman is installed. Install one, or name it with CONTAINER_ENGINE.")


def sources(given: Path | None = None) -> dict[str, str]:
    """Where this machine's builds fetch from, by the build arguments its file sets."""
    known = arguments()
    return {name: value for name, value in machine(given).items() if name in known}


def bases(given: dict[str, str]) -> dict[str, str]:
    """The images a build given these arguments pulls, each by the name of the stage that starts from it:
    {"ui": "docker.io/library/node:26-trixie-slim", ...}. A stage that starts from an earlier one has no
    image of its own. A stage the built image is not made from is not built, so its image is not pulled:
    with UV_FROM=base, that is the stage of UV_IMAGE."""
    values, starts, reads, stage = {**arguments(), **given}, {}, {}, None
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        if line.lstrip().startswith("#"):
            continue
        if found := re.fullmatch(r"FROM (\S+) AS (\w+)", line.strip()):
            stage = found[2]
            starts[stage] = re.sub(r"\$\{(\w+)\}", lambda name: values.get(name[1], ""), found[1])
            reads[stage] = {starts[stage]}
        elif stage:
            reads[stage].update(re.findall(r"\bfrom=(\w+)", line))  # COPY --from, and a mount from a stage
    built, wanted = set(), [stage]  # the last stage is the image
    while wanted:
        stage = wanted.pop()
        if stage in starts and stage not in built:
            built.add(stage)
            wanted.extend(reads[stage])
    return {stage: image for stage, image in starts.items() if stage in built and image not in starts}


def left_out(addresses: dict[str, str]) -> list[str]:
    """What an image built with these arguments is without: a line for each source that is "none"."""
    return [f"without {WITHOUT[name]} ({name}=none)" for name in WITHOUT if addresses.get(name) == "none"]


def plugins() -> list[str]:
    """The plug-ins of this machine's own that a build installs: the project folders and wheels in its plugins
    folder. Git ignores them, so they are no part of the commit an image is labelled with."""
    folder = ROOT / PLUGINS
    return sorted(entry.name for entry in (folder.iterdir() if folder.is_dir() else ())
                  if (entry / "pyproject.toml").is_file() or entry.suffix == ".whl")


def revision() -> str:
    """The commit the build's files are at, marked when they are not exactly that commit."""
    def git(*arguments):
        try:
            run = subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True)
        except OSError:
            return None  # a machine without git
        return run.stdout.strip() if run.returncode == 0 else None

    head = git("rev-parse", "HEAD")
    if not head:
        return "unknown"  # built from an archive of the source, not from a checkout
    return head + ("-dirty" if git("status", "--porcelain", "--", *CONTEXT) else "")


def version() -> str:
    return tomllib.loads((ROOT / "apps/catalog/pyproject.toml").read_text())["project"]["version"]


def secrets(given: list[str], file: Path | None = None) -> dict[str, Path]:
    """The files a build reads and does not keep: those given, else those of IHUB_BUILD_SECRETS in the
    environment, else those of that line in this machine's file."""
    listed = given or os.environ.get("IHUB_BUILD_SECRETS", "").split() or machine(file).get("IHUB_BUILD_SECRETS", "").split()
    files = {}
    for item in listed:
        name, equals, path = item.partition("=")
        if not equals or name not in SECRETS:
            raise SystemExit(f"A secret is NAME=FILE, where NAME is one of {', '.join(SECRETS)}: read {item!r}.")
        files[name] = Path(path).expanduser().resolve()
        if not files[name].is_file():
            raise SystemExit(f"The secret {name}: {files[name]} is not a file.")
    return files


def command(tag: str, addresses: dict[str, str], files: dict[str, Path], no_cache: bool = False,
            given: Path | None = None) -> list[str]:
    if "apt" in files:
        # apt reads that file in place of every other source, so a line that names one would be passed over.
        unread = [name for name in ("DEBIAN_MIRROR", "MICROSOFT_PACKAGES")
                  if addresses.get(name, "") not in ("", *WORDS.get(name, ()))]
        if unread:
            raise SystemExit(f"The secret apt says where every system package is fetched from, so "
                             f"{' and '.join(unread)} would not be read. Keep the secret or the "
                             f"{'lines' if len(unread) > 1 else 'line'}.")
    build = [engine(given), "build", "--file", "Dockerfile", "--tag", tag]
    for name, value in {**addresses, "REVISION": revision(), "VERSION": version()}.items():
        build += ["--build-arg", f"{name}={value}"]
    for name, path in files.items():
        build += ["--secret", f"id={name},src={path}"]
    return [*build, *(["--no-cache"] if no_cache else []), "."]


def machine_path(path: str | os.PathLike) -> str:
    """A path of Windows as the Podman machine reads it: C:\\Users\\me\\build\\netrc is /mnt/c/Users/me/build/netrc
    there. The machine mounts each drive under /mnt, so a path on no drive, a network share for one, has no
    place in it."""
    text = str(path)
    found = re.fullmatch(r"([A-Za-z]):[\\/]+(.*)", text)
    if not found:
        raise SystemExit(f"{text} is on no drive of this machine, so the Podman machine cannot read it. Keep the "
                         "checkout and the files a build reads on a local drive.")
    return f"/mnt/{found[1].lower()}/" + re.sub(r"[\\/]+", "/", found[2])


def in_machine(build: list[str], checkout: str | os.PathLike) -> list[str]:
    """The same build, run inside the Podman machine from the checkout as the machine sees it, with each
    secret file named as it is read there."""
    inside = []
    for word in build:
        name, source, path = word.partition(",src=")
        inside.append(f"{name}{source}{machine_path(path)}" if source and name.startswith("id=") else word)
    return [build[0], "machine", "ssh", f"cd {shlex.quote(machine_path(checkout))} && {shlex.join(inside)}"]


def through_machine(build: list[str], platform: str = sys.platform) -> bool:
    """Whether this build is one Podman's client on Windows cannot run itself: one that has secrets."""
    return platform == "win32" and build[0] == "podman" and "--secret" in build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", default=IMAGE, help=f"Name of the image (default {IMAGE})")
    parser.add_argument("--sources", type=Path, metavar="FILE",
                        help=f"This machine's lines, from a file other than {MACHINE} (as in {EXAMPLE})")
    parser.add_argument("--secret", action="append", default=[], metavar="NAME=FILE",
                        help=f"A file for the build to read and not keep: {', '.join(SECRETS)}")
    parser.add_argument("--no-cache", action="store_true", help="Build every step again")
    parser.add_argument("--print", action="store_true", dest="show", help="Print the build command and stop")
    args = parser.parse_args(argv)
    addresses = sources(args.sources)
    build = command(args.tag, addresses, secrets(args.secret, args.sources), args.no_cache, args.sources)
    if through_machine(build):
        build = in_machine(build, ROOT)
    print("+ " + shlex.join(build), flush=True)
    if own := plugins():
        print(f"  with this machine's plug-ins, from {PLUGINS}/: {', '.join(own)}", flush=True)
    for line in left_out(addresses):
        print(f"  {line}", flush=True)
    if args.show:
        return 0
    # Docker builds this file with BuildKit, its default builder since version 23. A machine that says
    # otherwise, as one whose docker command speaks to another engine may, is left as it is.
    return subprocess.run(build, cwd=ROOT, env={"DOCKER_BUILDKIT": "1", **os.environ}).returncode


if __name__ == "__main__":
    sys.exit(main())
