"""The Copilot repository profile: what GitHub Copilot's guides say of the files it reads from a repository.

The baseline is Copilot CLI, as its guides stood on `READ_ON`; the README of this package lists them. What the
editor and the cloud agent read differently is recognized apart from it: `.vscode/mcp.json`, prompt files and an
agent made for the editor are listed and take no part in a run. Personal, organization, enterprise, editor and
cloud settings are not in the repository, so nothing is known or claimed about them.

Where the guides are silent this profile does not guess. It says so in a problem of the asset, and refuses what
would change what an agent may do. Three choices are its own, because Copilot defines none:

- the order instructions are given in: from the repository's root to the folder worked in, then those that match
  a file, by path;
- a pattern in a folder's own `.github/instructions` is read from that folder and from the root, and either match
  counts;
- an instruction for every file (`**`) applies also when no file is named.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
import hashlib
import posixpath
import re

from . import globs, safe
from .model import (Agent, Asset, File, Include, Instruction, Kind, Problem, Prompt, Resource, Server, Skill,
                    ToolRequest)
from .source import LINK, Entry, Files

PROFILE = "copilot-repository/1"
LABEL = "Copilot repository files, as Copilot CLI reads them"
READ_ON = "2026-12-31"
# What a page says of the profile: how each part of Copilot's setup is treated here.
COVERAGE = (
    ("used", "Agents, skills and instructions kept in the repository"),
    ("listed", "MCP servers, prompt files, and what is made for the editor"),
    ("not inspected", "Personal, organization, enterprise, editor and cloud settings, which are not in the repository"),
)
AGENTS, PROMPTS, INSTRUCTIONS = ".github/agents/", ".github/prompts/", ".github/instructions/"
SKILLS = (".github/skills/", ".agents/skills/", ".claude/skills/")
# In the order they are given within one folder. The two in a folder of their own are recognized first.
GENERAL = (".github/copilot-instructions.md", "AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md", "GEMINI.md")
_RECOGNIZED = sorted(GENERAL, key=lambda name: "/" not in name)
INCLUDING = {".github/copilot-instructions.md", "AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md"}
SERVERS, EDITOR_SERVERS = (".mcp.json", ".github/mcp.json"), ".vscode/mcp.json"
# Rules are written in prose. An include or a skill's reference of another type is named and not read.
PROSE = frozenset({"", ".md", ".mdx", ".markdown", ".txt", ".rst", ".adoc"})
# Types that tell a file named with `@` from a person's name or a package. A name of another type is ignored.
_OTHER_FILES = frozenset((".json .jsonc .yaml .yml .toml .xml .html .csv .sql .py .ts .tsx .js .jsx .java .cs .go .rs "
                          ".sh .ps1 .ini .cfg .env .lock").split())
INCLUDE_DEPTH = 5
PROMPT_CHARS, NAME_CHARS, DESCRIPTION_CHARS = 30_000, 64, 1_024
# Copilot's own tools and the other names it accepts for them, whatever the case of their letters.
TOOLS = {"execute": ("shell", "bash", "powershell"), "read": ("notebookread",),
         "edit": ("multiedit", "write", "notebookedit"), "search": ("grep", "glob"), "agent": ("custom-agent", "task"),
         "web": ("websearch", "webfetch"), "todo": ("todowrite",)}
_TOOL_NAMES = {name: tool for tool, others in TOOLS.items() for name in (tool, *others)}
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_AGENT_FIELDS = {"name", "description", "tools", "target", "user-invocable"}
_AGENT_UNSUPPORTED = {"model", "mcp-servers", "handoffs", "metadata", "argument-hint", "disable-model-invocation", "infer",
                      "strict-tools-list", "include-custom-instructions", "model-policy"}
_SKILL_FIELDS = {"name", "description", "allowed-tools", "user-invocable"}
_SKILL_UNSUPPORTED = {"license", "compatibility", "metadata", "argument-hint", "disable-model-invocation", "model"}


# ---------------------------------------------------------------- which files count

@dataclass(frozen=True)
class Place:
    """What a path is by its place in the repository. `folder` is where it applies from, or a skill's package."""
    kind: Kind
    form: str
    folder: str = ""


def place_of(path: str) -> Place | None:
    """What Copilot reads at this path, or None for a file that is none of its own."""
    if not path.endswith((".md", "mcp.json")):  # asked of every file of a large repository
        return None
    if path.startswith(AGENTS):
        return Place("agent", "agent") if path.endswith(".md") else None
    if path.startswith(PROMPTS):
        return Place("prompt", "prompt") if path.endswith(".prompt.md") else None
    if (package := package_of(path)) is not None:
        return Place("skill", "skill", package) if path == package + "/SKILL.md" else None
    if path == EDITOR_SERVERS:
        return Place("mcp_server", "editor")
    for known, kind, form in ((_RECOGNIZED, "instruction", "general"), (SERVERS, "mcp_server", "cli")):
        for name in known:
            if path == name or path.endswith("/" + name):
                return Place(kind, form, path[:-len(name)].rstrip("/"))
    if path.endswith(".instructions.md"):
        before, found, _ = ("/" + path).partition("/" + INSTRUCTIONS)
        if found:
            return Place("instruction", "matching", before.strip("/"))
    return None


def package_of(path: str) -> str | None:
    """The folder of the skill a path belongs to."""
    root = next((root for root in SKILLS if path.startswith(root)), None)
    if root is None:
        return None
    name, inside, _ = path[len(root):].partition("/")
    return root + name if inside and name else None


def _is_prose(path: str) -> bool:
    name = path.rpartition("/")[2]
    return not name.startswith(".") and _suffix(name) in PROSE


def _suffix(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def keeps(entry: Entry) -> bool:
    """Whether a file of the tree matters: one Copilot reads, a file of a skill, prose that another file may
    bring in, or a link or a submodule where those would be."""
    path = entry.path
    return (_is_prose(path) or place_of(path) is not None or package_of(path) is not None or
            not entry.regular and _holds_more(path))


def _holds_more(path: str) -> bool:
    """Whether a link or a submodule at this path stands for a folder of Copilot's, or for one above or inside."""
    here = path + "/"
    return any(here.startswith(folder) or folder.startswith(here) for folder in (AGENTS, PROMPTS, INSTRUCTIONS, *SKILLS))


# ---------------------------------------------------------------- what has been read, and what is still needed

def recognized(entries: Mapping[str, Entry]) -> set[str]:
    return {path for path in entries if place_of(path) is not None}


def wants(files: Files) -> set[str]:
    """Texts that what has been read points at and that have not been read: a file an instruction includes, and
    the references a skill names."""
    found: set[str] = set()
    for path in files.texts:
        place = place_of(path)
        if place is None:
            continue
        if place.form == "general" and _includes_from(path):
            found |= {one.path for one in _brought_in(path, files) if one.path and not files.seen(one.path)}
        elif place.form == "skill":
            found |= {resource.path for resource in _resources(path, place.folder, files)
                      if resource.used and not files.seen(resource.path)}
    return found


def _includes_from(path: str) -> bool:
    return any(path == name or path.endswith("/" + name) for name in INCLUDING)


_FENCE = re.compile(r"[ \t]{0,3}(`{3,}|~{3,})")
_CODE = re.compile(r"`[^`\n]*`")
_INCLUDE = re.compile(r"(?:^|(?<=[\s(\"']))@([^\s)\"'`,;<>|]+)")


def _prose_lines(text: str) -> Iterable[str]:
    """The lines outside fenced code, with code spans blanked: an include is prose and never an example."""
    fence = None
    for line in text.split("\n"):
        mark = _FENCE.match(line)
        if fence is None and mark:
            fence = mark.group(1)
        elif fence is not None:
            if mark and mark.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
        else:
            yield _CODE.sub(" ", line)


def includes_of(path: str, text: str, entries: Mapping[str, Entry]) -> tuple[Include, ...]:
    """The files a text names with `@`, from its own folder. A mention that names no file, such as a person's
    name, is not an include."""
    folder, out = posixpath.dirname(path), {}
    for line in _prose_lines(text):
        for written in _INCLUDE.findall(line):
            written = written.rstrip(".:!?*_")
            if not written or written in out:
                continue
            if written.startswith(("/", "~")):
                out[written] = Include(written, problem="It names a file outside the repository, which Copilot does not read either")
                continue
            found = posixpath.normpath(posixpath.join(folder, written))
            if found == ".." or found.startswith("../"):
                out[written] = Include(written, problem="It names a file outside the repository, which is not read")
            elif found in entries:
                entry, place = entries[found], place_of(found)
                problem = ("It is a link or a submodule, which is not followed" if not entry.regular else
                           "It is not Markdown or plain text, so it is not read" if not _is_prose(found) else
                           f"It is {'an agent' if place.kind == 'agent' else f'a {place.kind}'}, which is no rule to bring in"
                           if place is not None and place.kind != "instruction" else None)
                out[written] = Include(written, found, problem)
            elif written.startswith(("./", "../")) or _suffix(written) in PROSE - {""}:
                out[written] = Include(written, problem=f"There is no {found}")
            elif posixpath.basename(written).startswith(".") or _suffix(written) in _OTHER_FILES:
                out[written] = Include(written, problem="It is not Markdown or plain text, so it is not read")
    return tuple(out.values())


def _includes(path: str, files: Files) -> tuple[Include, ...]:
    """What a text that has been read includes."""
    key = "includes", path
    if key not in files.memo:
        files.memo[key] = includes_of(path, files.texts[path], files.entries)
    return files.memo[key]


def _brought_in(path: str, files: Files) -> list[Include]:
    """What a file includes, and what that includes in turn, as far as it has been read. Each file once."""
    out, seen, waiting = [], {path}, [(path, 0)]
    while waiting:
        current, depth = waiting.pop(0)
        if depth >= INCLUDE_DEPTH or current not in files.texts:
            continue
        for one in _includes(current, files):
            if one.path is None or one.problem or one.path in seen:
                continue
            seen.add(one.path)
            out.append(one)
            waiting.append((one.path, depth + 1))
    return out


_PATHLIKE = re.compile(r"[\w./-]+")


def _resources(path: str, folder: str, files: Files) -> tuple[Resource, ...]:
    """The other files of a skill's package. One the skill's text names, and that is prose, is used with it."""
    if "packages" not in files.memo:
        files.memo["packages"] = held = {}
        for other in sorted(files.entries):
            if (package := package_of(other)) is not None:
                held.setdefault(package, []).append(other)
    named = {found.removeprefix("./").rstrip(".") for found in _PATHLIKE.findall(files.texts.get(path, ""))}
    out = []
    for other in files.memo["packages"].get(folder, ()):
        if other == path:
            continue
        inside, entry = other[len(folder) + 1:], files.entries[other]
        reason = ("It is a link or a submodule, which is not followed" if not entry.regular else
                  "It is not Markdown or plain text: it is never read or run" if not _is_prose(other) else
                  "The skill's text does not name it" if inside not in named else "")
        out.append(Resource(other, entry.size, entry.digest, used=not reason, reason=reason))
    return tuple(out)


# ---------------------------------------------------------------- what a file says

def assets(files: Files, *, package_files: int = 200) -> list[Asset]:
    """Every asset of the commit, those that cannot be used among them, in the order lists show them."""
    out: list[Asset] = []
    brought: dict[str, Asset] = {}  # texts that others bring in, each once
    for path in sorted(recognized(files.entries)):
        place, entry = place_of(path), files.entries[path]
        found = _unread(path, place, entry, files) or _READ[place.form](path, place, entry, files)
        out += found
        if place.form == "general" and path in files.texts and _includes_from(path):
            for one in _brought_in(path, files):
                if place_of(one.path) is None:
                    brought.setdefault(one.path, _file(one.path, files))
    for at, asset in enumerate(out):
        if asset.kind != "skill":
            continue
        if len(asset.detail.resources) > package_files:
            out[at] = replace(asset, detail=replace(asset.detail, resources=asset.detail.resources[:package_files]),
                              problems=(*asset.problems, Problem("too_many_files", f"The skill holds more than {package_files} "
                                                                 "files. Move what it does not need elsewhere.", "invalid")))
            continue
        for resource in asset.detail.resources:
            if resource.used:
                brought.setdefault(resource.path, _file(resource.path, files))
    return _told_apart(out) + [brought[path] for path in sorted(brought)]


def unfollowed(entries: Mapping[str, Entry]) -> list[Problem]:
    """Folders of Copilot's that are a link or a submodule: what they hold is not seen."""
    out = []
    for path, entry in sorted(entries.items()):
        if entry.regular or place_of(path) is not None or package_of(path) is not None or not _holds_more(path):
            continue
        what = "a symbolic link" if entry.mode == LINK else "a submodule"
        out.append(Problem("not_followed", f"{path} is {what}, which is not followed: what it holds is not read."))
    return out


def _unread(path: str, place: Place, entry: Entry, files: Files) -> list[Asset] | None:
    """The asset of a file that was not read, with the reason."""
    if path in files.texts:
        return None
    if entry.mode == LINK:
        problem = Problem("link", "It is a symbolic link, which is not followed.", "incompatible")
    else:
        problem = Problem("unreadable", f"The file {files.refused.get(path, 'was not read')}.", "invalid")
    name = posixpath.basename(place.folder) if place.kind == "skill" else posixpath.basename(path)
    detail = {"agent": lambda: Agent(id=agent_id(path)), "skill": lambda: Skill(directory=place.folder),
              "instruction": lambda: Instruction(form=place.form, directory=place.folder),
              "mcp_server": lambda: Server(format=place.form, directory=place.folder), "prompt": Prompt}[place.kind]()
    return [Asset(place.kind, path, name, entry.digest, detail, problems=(problem,))]


def _word(value) -> str | None:
    """A value a person wrote as one word or line."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return " ".join(str(value).split()) or None


def _words(value) -> tuple[str, ...] | None:
    """A list of words, or text that separates them by commas. None for anything else."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        return None
    words = [_word(item) for item in value if not (isinstance(item, str) and not item.strip())]
    return None if None in words else tuple(dict.fromkeys(words))


def _named(fields: Mapping, among: set[str]) -> tuple[str, ...]:
    """The names, and never the values, of the fields that are `among` these."""
    return tuple(sorted(name[:60] for name in fields if name in among and name.isprintable()))[:20]


def _head(path: str, files: Files) -> tuple[dict, str, list[Problem]]:
    """A file's front matter and body. A file whose front matter cannot be read keeps neither."""
    try:
        fields, body = safe.front_matter(files.texts[path])
    except safe.Malformed as error:
        return {}, "", [Problem("malformed", f"The file {error}.", "invalid")]
    return fields or {}, body.strip("\n"), []


def _flag(fields: Mapping, name: str, default: bool, problems: list[Problem]) -> bool:
    value = fields.get(name, default)
    if not isinstance(value, bool):
        problems.append(Problem("malformed", f"`{name}` must be true or false.", "invalid"))
        return False
    return value


def _required(fields: Mapping, name: str, what: str, problems: list[Problem]) -> str:
    """A field the format asks for. Front matter that could not be read has said so already."""
    text = _word(fields.get(name))
    if text is None and not any(problem.code == "malformed" for problem in problems):
        problems.append(Problem(f"no_{name}", f"{what} needs a `{name}` in its front matter.", "invalid"))
    return text or ""


def agent_id(path: str) -> str:
    """The name Copilot CLI knows an agent by: its path below `.github/agents` with `--` for each folder."""
    name = path.removeprefix(AGENTS)
    return (name.removesuffix(".agent.md") if name.endswith(".agent.md") else name.removesuffix(".md")).replace("/", "--")


def tool_request(fields: Mapping, problems: list[Problem]) -> ToolRequest:
    """What `tools` asks for. Left out, `["*"]`, a list and `[]` stay four different things."""
    if "tools" not in fields:
        return ToolRequest("omitted")
    names = _words(fields["tools"])
    if names is None:
        problems.append(Problem("malformed", "`tools` must be a list of tool names, or [] for none.", "invalid"))
        return ToolRequest("none")
    if "*" in names:
        return ToolRequest("all", names)
    return ToolRequest("list" if names else "none", names)


def _agent(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    fields, body, problems = _head(path, files)
    description = _required(fields, "description", "An agent", problems)
    tools = tool_request(fields, problems)
    target, made_for = fields.get("target"), _word(fields.get("target"))
    if made_for not in (None, "github-copilot"):
        problems.append(Problem("target", f"It is made for `{made_for[:40]}` alone (`target`), which is not what runs here.", "incompatible"))
    elif made_for is None and target is not None:
        problems.append(Problem("malformed", "`target` must be text.", "invalid"))
    selectable = _flag(fields, "user-invocable", True, problems)
    if not selectable and not any(problem.weight == "invalid" for problem in problems):
        problems.append(Problem("not_selectable", "A person cannot pick it (`user-invocable: false`).", "incompatible"))
    if len(body) > PROMPT_CHARS:
        problems.append(Problem("too_long", f"Its text is longer than the {PROMPT_CHARS:,} characters Copilot allows an agent.", "invalid"))
    model = _word(fields.get("model"))
    servers, declared = [], fields.get("mcp-servers")
    if declared is not None:
        servers = _server_assets(declared, path, entry.digest, "agent", "", "`mcp-servers`")
        if servers and not servers[0].item:
            problems += [replace(problem, weight="note") for problem in servers[0].problems]
            servers = []
    detail = Agent(id=agent_id(path), tools=tools, target=made_for, model=model and model[:120], selectable=selectable,
                   servers=tuple(server.item for server in servers), unsupported=_named(fields, _AGENT_UNSUPPORTED),
                   unknown=_named(fields, set(fields) - _AGENT_FIELDS - _AGENT_UNSUPPORTED))
    name = _word(fields.get("name")) or detail.id
    return [Asset("agent", path, name[:200], entry.digest, detail, description=description[:DESCRIPTION_CHARS], body=body,
                  problems=tuple(problems)), *servers]


def _general(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    text = files.texts[path].strip("\n")
    included = tuple(_checked(one, files) for one in _includes(path, files)) if _includes_from(path) else ()
    return [Asset("instruction", path, posixpath.basename(path), entry.digest,
                  Instruction("general", place.folder, includes=included), body=text, problems=_missing(included))]


def _checked(one: Include, files: Files) -> Include:
    if one.path is not None and one.problem is None and one.path not in files.texts:
        why = files.refused.get(one.path)
        return replace(one, problem=f"The file {why}" if why else "It is included too deep, so it was not read")
    return one


def _missing(included: Iterable[Include]) -> tuple[Problem, ...]:
    return tuple(Problem("include", f"`@{one.written[:200]}` was not included. {one.problem}.") for one in included if one.problem)


def _file(path: str, files: Files) -> Asset:
    entry, problems = files.entries[path], ()
    text = files.texts.get(path)
    if text is None:
        problems = (Problem("unreadable", f"The file {files.refused.get(path, 'was not read')}.", "invalid"),)
    included = tuple(_checked(one, files) for one in _includes(path, files)) if text and package_of(path) is None else ()
    return Asset("file", path, posixpath.basename(path), entry.digest, File(included), body=(text or "").strip("\n"),
                 problems=problems + _missing(included))


def _matching(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    fields, body, problems = _head(path, files)
    patterns: tuple[str, ...] = ()
    if problems:
        pass
    elif "applyTo" not in fields:
        problems.append(Problem("no_pattern", "It has no `applyTo`, and Copilot's guide does not say when such a file "
                                "applies. It is left out."))
    else:
        value = fields["applyTo"]
        found = [one for item in value for one in globs.split(item)] if isinstance(value, list) and all(
            isinstance(item, str) for item in value) else globs.split(value) if isinstance(value, str) else None
        if not found:
            problems.append(Problem("malformed", "`applyTo` must be a pattern, or several separated by commas.", "invalid"))
        elif len(found) > globs.PATTERNS:
            problems.append(Problem("malformed", f"`applyTo` holds more than {globs.PATTERNS} patterns.", "invalid"))
        else:
            patterns = tuple(found)
            for pattern in patterns:
                try:
                    globs.parse(pattern)
                except globs.Unsupported as error:
                    problems.append(Problem("pattern", f"The pattern `{pattern[:120]}` of `applyTo` cannot be read: {error}.", "invalid"))
    excluded = _words(fields["excludeAgent"]) if "excludeAgent" in fields else ()
    if excluded is None:
        problems.append(Problem("malformed", "`excludeAgent` must name an agent.", "invalid"))
    for name in set(excluded or ()) - {"cloud-agent", "code-review"}:
        problems.append(Problem("exclude_agent", f"`excludeAgent` names `{name[:40]}`, which Copilot's guide does not."))
    return [Asset("instruction", path, posixpath.basename(path), entry.digest,
                  Instruction("matching", place.folder, patterns, excluded or ()),
                  description=(_word(fields.get("description")) or "")[:DESCRIPTION_CHARS], body=body, problems=tuple(problems))]


def _skill(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    fields, body, problems = _head(path, files)
    folder = posixpath.basename(place.folder)
    name = _required(fields, "name", "A skill", problems)
    if name and (len(name) > NAME_CHARS or not _SKILL_NAME.fullmatch(name)):
        problems.append(Problem("name", f"The name of a skill is at most {NAME_CHARS} lowercase letters, digits and single "
                                "hyphens.", "invalid"))
    elif name and name != folder:
        problems.append(Problem("name_folder", f"It is called `{name}` and its folder `{folder[:80]}`: the format asks for "
                                "the same name."))
    description = _required(fields, "description", "A skill", problems)
    if len(description) > DESCRIPTION_CHARS:
        problems.append(Problem("long_description", f"Its description is longer than {DESCRIPTION_CHARS:,} characters."))
    allowed = fields.get("allowed-tools")
    hints = tuple(allowed.replace(",", " ").split()) if isinstance(allowed, str) else _words(allowed) if allowed is not None else ()
    if hints is None:
        problems.append(Problem("malformed", "`allowed-tools` must be a list of tool names."))
    if not _flag(fields, "user-invocable", True, problems) and isinstance(fields.get("user-invocable"), bool):
        problems.append(Problem("not_selectable", "A person cannot pick it (`user-invocable: false`).", "incompatible"))
    resources = _resources(path, place.folder, files)
    for resource in resources:
        if resource.used and resource.path in files.refused:
            problems.append(Problem("resource", f"{resource.path} is named by the skill, and the file {files.refused[resource.path]}.",
                                    "invalid"))
    # The whole package: another file of it changes the skill, whether or not this app reads that file.
    held = sorted((other.path[len(place.folder):], other.digest) for other in resources)
    package = hashlib.sha256(repr([("/SKILL.md", entry.digest), *held]).encode()).hexdigest()
    detail = Skill(place.folder, hints or (), resources, _named(fields, _SKILL_UNSUPPORTED),
                   _named(fields, set(fields) - _SKILL_FIELDS - _SKILL_UNSUPPORTED))
    return [Asset("skill", path, (name or folder)[:200], package, detail, description=description[:DESCRIPTION_CHARS],
                  body=body, problems=tuple(problems))]


def _prompt(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    fields, body, problems = _head(path, files)
    name = _word(fields.get("name")) or posixpath.basename(path).removesuffix(".prompt.md")
    return [Asset("prompt", path, name[:200], entry.digest, Prompt(_named(fields, set(fields) - {"name", "description"})),
                  description=(_word(fields.get("description")) or "")[:DESCRIPTION_CHARS], body=body, problems=tuple(problems))]


def _servers(path: str, place: Place, entry: Entry, files: Files) -> list[Asset]:
    editor = place.form == "editor"
    try:
        data = safe.load_json(files.texts[path], comments=editor)
    except safe.Malformed as error:
        return [_server_file(path, entry.digest, place, f"The file {error}.")]
    if not isinstance(data, dict):
        return [_server_file(path, entry.digest, place, "The file must be a list of named servers.")]
    if editor:
        if not isinstance(data.get("servers", {}), dict):
            return [_server_file(path, entry.digest, place, "`servers` must be a list of named servers.")]
        return _server_assets(data.get("servers", {}), path, entry.digest, "editor", place.folder, "`servers`")
    if "mcpServers" not in data and isinstance(data.get("servers"), dict) and not {"command", "url"} & set(data["servers"]):
        return [_server_file(path, entry.digest, place, "It uses `servers`, the editor's format. Copilot CLI reads `mcpServers`.")]
    return _server_assets(data.get("mcpServers", data), path, entry.digest, "cli", place.folder, "`mcpServers`")


def _server_file(path: str, digest: str, place: Place, message: str) -> Asset:
    return Asset("mcp_server", path, posixpath.basename(path), digest, Server(format=place.form, directory=place.folder),
                 problems=(Problem("malformed", message, "invalid"),))


_TRANSPORTS = {"stdio": "stdio", "local": "stdio", "http": "http", "streamable-http": "http", "sse": "sse"}
_TOOL_NAME = re.compile(r"[\w.*/:-]{1,120}")


def _server_assets(declared, path: str, digest: str, form: str, folder: str, where: str) -> list[Asset]:
    """One asset for each declared server. Only its name, its transport and the names of the tools it is narrowed
    to are taken from the declaration. The rest configures a connection this app never makes, and is dropped."""
    if not isinstance(declared, dict):
        return [Asset("mcp_server", path, posixpath.basename(path), digest, Server(format=form, directory=folder),
                      problems=(Problem("malformed", f"{where} must be a list of named servers.", "invalid"),))]
    out = []
    for name, given in declared.items():
        problems, transport, tools = [], "unknown", ()
        if not name.strip() or len(name) > 200 or not name.isprintable():
            problems.append(Problem("name", "A server's name must be short, plain text.", "invalid"))
            name = f"server {len(out) + 1}"
        if not isinstance(given, dict):
            problems.append(Problem("malformed", "A server must be a list of named settings.", "invalid"))
        else:
            kind = given.get("type")
            if kind is None:
                transport = "stdio" if "command" in given else "http" if "url" in given else "unknown"
            elif isinstance(kind, str):
                transport = _TRANSPORTS.get(kind.casefold(), "unknown")
            if transport == "unknown":
                problems.append(Problem("transport", "It does not say how the server is reached in a way Copilot's guide "
                                        "names.", "invalid"))
            if isinstance(given.get("tools"), list):
                tools = tuple(tool for tool in given["tools"] if isinstance(tool, str) and _TOOL_NAME.fullmatch(tool))[:200]
        out.append(Asset("mcp_server", path, name, digest, Server(transport, form, folder, tools), item=name,
                         problems=tuple(problems)))
    return out


_READ = {"agent": _agent, "general": _general, "matching": _matching, "skill": _skill, "prompt": _prompt,
         "cli": _servers, "editor": _servers}


def _told_apart(found: list[Asset]) -> list[Asset]:
    """The assets with those that share a name marked: Copilot's guides do not say which one of two agents with
    one ID, or of two different skills with one name, is used."""
    same: dict[tuple[str, str], list[Asset]] = {}
    for asset in found:
        if asset.kind in ("agent", "skill"):
            same.setdefault((asset.kind, (asset.detail.id if asset.kind == "agent" else asset.name).casefold()), []).append(asset)
    marked = {}
    for (kind, _), group in same.items():
        if len(group) < 2:
            continue
        first, copies = group[0], kind == "skill" and len({asset.digest for asset in group}) == 1
        for asset in group:
            others = ", ".join(other.path for other in group if other is not asset)
            if copies and asset is first:
                continue
            problem = (Problem("copy", f"It is the same skill as {first.path}, which is the one to pick.", "incompatible") if copies else
                       Problem("same_name", f"{'The ID' if kind == 'agent' else 'The name'} is also that of {others}, and "
                               "Copilot's guide does not say which one is used. Rename one of them.", "incompatible"))
            marked[asset.key] = replace(asset, problems=(*asset.problems, problem))
    return [marked.get(asset.key, asset) for asset in found]


# ---------------------------------------------------------------- what applies

@dataclass(frozen=True)
class Applies:
    """An instruction, or a file one brings in, that a run is given, and why. `copies` are other files with the
    very same text."""
    asset: Asset
    reason: str
    brought_by: str | None = None
    copies: tuple[str, ...] = ()


@dataclass(frozen=True)
class LeftOut:
    """An instruction that a run is not given, and why. `stops` when the run would then follow fewer rules than
    the repository sets, and nobody can tell which."""
    asset: Asset
    reason: str
    stops: bool = False


def inside(path: str, what: str = "path") -> str:
    """A path of the repository as `a/b`, from what somebody typed, or a ValueError for one that leaves it."""
    text = path.strip().removeprefix("./").removesuffix("/")
    if text in ("", ".") and not path.strip().startswith("/"):
        return ""
    if len(text) > 400 or "\\" in text or not text.isprintable() or text.startswith("~") or any(
            part in ("", ".", "..") for part in text.split("/")):
        raise ValueError(f"A {what} is written from the top of the repository, like reports/licenses.sql")
    return text


def _above(path: str) -> list[str]:
    """The folders a path is in, from the repository's root to its own."""
    parts = path.split("/") if path else []
    return ["/".join(parts[:n]) for n in range(len(parts) + 1)]


def applicable(found: Sequence[Asset], directory: str = "", targets: Sequence[str] = ()) -> tuple[list[Applies], list[LeftOut]]:
    """The instructions that apply when working in `directory` on the files `targets`, in the order they are
    given, and those that do not, each with its reason. Both are paths of the repository (`inside`)."""
    by_path = {asset.path: asset for asset in found if asset.kind in ("instruction", "file")}
    working = _above(directory)
    along = {folder: target for target in targets for folder in _above(posixpath.dirname(target))}
    chosen: list[Applies] = []
    left: list[LeftOut] = []
    for asset in sorted((asset for asset in by_path.values() if asset.kind == "instruction"), key=_given_order):
        detail = asset.detail
        if detail.form == "general":
            reason, applies = _general_reason(detail, working, along)
            may_apply = applies
        else:
            found_here = detail.directory in ("", directory) or detail.directory in along
            reason, applies = _matching_reason(detail, found_here, targets)
            may_apply = found_here and bool(targets)
        broken = next((problem.message for problem in asset.problems if problem.weight == asset.state), "")
        if asset.state == "invalid" and may_apply:
            left.append(LeftOut(asset, f"{broken} It may set a rule for this, so nothing runs until it is fixed.", stops=True))
        elif broken:
            left.append(LeftOut(asset, broken))
        elif applies:
            chosen.append(Applies(asset, reason))
        else:
            left.append(LeftOut(asset, reason))
    given = _once_each(chosen, by_path)
    paths = {one.asset.path for one in given}  # one left out by its place may still be brought in by another
    return given, [one for one in left if one.asset.path not in paths]


def _given_order(asset: Asset):
    detail = asset.detail
    if detail.form == "matching":
        return 1, 0, "", 0, asset.path
    name = asset.path[len(detail.directory):].lstrip("/")
    return 0, len(detail.directory.split("/")) if detail.directory else 0, detail.directory, GENERAL.index(name), asset.path


def _general_reason(detail: Instruction, working: Sequence[str], along: Mapping[str, str]) -> tuple[str, bool]:
    folder = detail.directory
    if not folder:
        return "It applies to the whole repository", True
    if folder in working:
        return f"It applies in {folder}, where the work is", True
    if folder in along:
        return f"It applies to {along[folder]}, which is in {folder}", True
    return f"It applies in {folder}, and nothing named is there", False


def _matching_reason(detail: Instruction, found_here: bool, targets: Sequence[str]) -> tuple[str, bool]:
    if "cloud-agent" in detail.excluded_agents:
        return "It leaves out Copilot's cloud agent (`excludeAgent`), and Copilot CLI then does not read it either", False
    if not detail.patterns:
        return "It does not say which files it applies to", False
    if not found_here:
        return f"It belongs to {detail.directory}, and nothing named is there", False
    shown = ", ".join(detail.patterns[:5])
    inner = detail.directory + "/" if detail.directory else ""
    for pattern in detail.patterns:
        try:
            if globs.every_file(pattern):
                return f"It applies to every file ({pattern})", True
            hit = next((target for target in targets if globs.matches(pattern, target) or
                        inner and target.startswith(inner) and globs.matches(pattern, target[len(inner):])), None)
        except globs.Unsupported:
            continue  # said by a problem of the asset
        if hit:
            return f"It applies to {hit} ({pattern})", True
    return f"It applies to {shown}, and no file is named" if not targets else f"It applies to {shown}, which matches no file named", False


def _once_each(chosen: list[Applies], by_path: Mapping[str, Asset]) -> list[Applies]:
    """The instructions with the files they bring in after them, each path and each text once."""
    out: list[Applies] = []
    paths = {one.asset.path for one in chosen}
    texts: dict[str, int] = {}

    def add(one: Applies):
        at = texts.get(one.asset.digest)
        if at is not None:
            if out[at].asset.path != one.asset.path:
                out[at] = replace(out[at], copies=(*out[at].copies, one.asset.path))
            return
        texts[one.asset.digest] = len(out)
        out.append(one)

    for one in chosen:
        add(one)
        waiting = [(include, one.asset.path) for include in one.asset.detail.includes]
        while waiting:
            include, by = waiting.pop(0)
            brought = by_path.get(include.path) if include.path and not include.problem else None
            if brought is None or brought.path in paths or brought.state != "ready":
                continue
            paths.add(brought.path)
            add(Applies(brought, f"{by} includes it", brought_by=by))
            waiting += [(inner, brought.path) for inner in brought.detail.includes]
    return out


# ---------------------------------------------------------------- tools and servers

@dataclass(frozen=True)
class Asked:
    """One tool an agent asks for. `kind` is `every` (all there is), `own` for a tool of Copilot itself (`tool`
    is its usual name), `server` for one of an MCP server or all of them, and `other` for a name that is neither."""
    selector: str
    kind: str
    tool: str = ""


def asked_for(request: ToolRequest) -> list[Asked]:
    if request.mode in ("omitted", "all"):
        return [Asked("*", "every")]
    out = []
    for selector in request.selectors:
        if own := _TOOL_NAMES.get(selector.casefold()):
            out.append(Asked(selector, "own", own))
        else:
            server, slash, tool = selector.partition("/")
            out.append(Asked(selector, "server" if slash and server and tool else "other"))
    return out


def covers(asked: Asked, tool: str) -> bool:
    """Whether what is asked for covers the MCP tool `server/tool`."""
    if asked.kind == "every":
        return True
    return asked.kind == "server" and (asked.selector == tool or
                                       asked.selector.endswith("/*") and tool.startswith(asked.selector[:-1]))


def servers_in_effect(found: Sequence[Asset], directory: str = "", agent: Asset | None = None) -> dict[str, Asset]:
    """The MCP declaration Copilot CLI would use for each server name when working in `directory`: the agent's own,
    then the nearest folder's, and in one folder `.mcp.json` before `.github/mcp.json`."""
    working, nearest = _above(directory), []
    for asset in found:
        if asset.kind != "mcp_server" or not asset.item or asset.state == "invalid":
            continue
        detail = asset.detail
        if detail.format == "agent" and agent is not None and asset.path == agent.path:
            nearest.append(((-1, 0), asset))
        elif detail.format == "cli" and detail.directory in working:
            nearest.append(((len(working) - working.index(detail.directory), asset.path.endswith(SERVERS[1])), asset))
    out: dict[str, Asset] = {}
    for _, asset in sorted(nearest, key=lambda one: one[0]):
        out.setdefault(asset.item, asset)
    return out


@dataclass(frozen=True)
class Related:
    """An asset that has to do with another, and how, in a sentence about this one."""
    asset: Asset
    how: str


def related(found: Sequence[Asset], asset: Asset) -> list[Related]:
    """What has to do with this asset in its repository. For an agent, the instructions it is given when no file or
    folder is named, and the servers whose tools it asks for. For a server, the agents that ask. For a text, the
    ones it brings in and the ones that bring it in."""
    if asset.kind == "agent":
        servers = servers_in_effect(found, "", asset)
        return ([Related(one.asset, one.reason) for one in applicable(found)[0]] +
                [Related(server, "It declares a server whose tools the agent asks for")
                 for name, server in servers.items() if _asks(asset, name)])
    if asset.kind == "mcp_server":
        return [Related(agent, "It asks for tools of this server") for agent in found
                if agent.kind == "agent" and asset.item and _asks(agent, asset.item)]
    here = set(_leads_to(asset))
    return ([Related(one, "It is brought in by this one") for one in found if one.path in here] +
            [Related(one, "It brings this one in") for one in found if asset.path in _leads_to(one)])


def _asks(agent: Asset, server: str) -> bool:
    return any(asked.kind == "every" or asked.kind == "server" and asked.selector.partition("/")[0] == server
               for asked in asked_for(agent.detail.tools))


def _leads_to(asset: Asset) -> list[str]:
    """The texts that are read with this one."""
    if isinstance(asset.detail, Skill):
        return [resource.path for resource in asset.detail.resources if resource.used]
    if isinstance(asset.detail, Instruction | File):
        return [include.path for include in asset.detail.includes if include.path and not include.problem]
    return []
