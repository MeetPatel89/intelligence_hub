"""The Copilot repository profile: what each file is, whether it can be used, and what applies where."""
from dataclasses import asdict
import json

import pytest

from ihub_assets import ToolRequest, copilot, detail_from_json, detail_to_json, read
from ihub_assets.testing import Repository, link, submodule

STEWARD = """---
name: Data Steward
description: Explain published metric definitions using evidence.
tools: ["catalog/get_metric", "catalog/get_lineage"]
---
Explain the metric at its published grain and cite object IDs.
"""
SKILL = """---
name: explain-metric
description: Explain the grain, filters and source lineage of a metric.
---
Start with the unit being counted. Identify the deduplication rule.
"""


def found(files: dict, **limits) -> dict:
    """The assets of a repository with these files, by path (and by server for one that declares servers)."""
    repository = Repository(files)
    inventory = read(repository, repository.resolve("main"), **limits)
    return {asset.path + (f"#{asset.item}" if asset.item else ""): asset for asset in inventory.assets}


def agent(front: str, body: str = "Do it.", path: str = ".github/agents/a.agent.md"):
    return found({path: f"---\n{front}\n---\n{body}\n"})[path]


def codes(asset) -> list[str]:
    return [problem.code for problem in asset.problems]


def given(assets: dict, directory: str = "", targets: tuple = ()) -> list[str]:
    return [one.asset.path for one in copilot.applicable(list(assets.values()), directory, targets)[0]]


def left_out(assets: dict, directory: str = "", targets: tuple = ()) -> dict[str, str]:
    return {one.asset.path: one.reason for one in copilot.applicable(list(assets.values()), directory, targets)[1]}


# ---------------------------------------------------------------- agents

def test_an_agent_is_known_by_its_path_and_shown_by_its_name():
    assets = found({".github/agents/data/steward.agent.md": STEWARD, ".github/agents/review.md": STEWARD,
                    "docs/agents/x.agent.md": STEWARD, "src/.github/agents/y.agent.md": STEWARD})
    assert {path: (asset.detail.id, asset.name, asset.state) for path, asset in assets.items()} == {
        ".github/agents/data/steward.agent.md": ("data--steward", "Data Steward", "ready"),
        ".github/agents/review.md": ("review", "Data Steward", "ready")}
    assert assets[".github/agents/review.md"].body == "Explain the metric at its published grain and cite object IDs."
    assert agent("description: No name of its own").name == "a"


@pytest.mark.parametrize("first, second", [
    (".github/agents/steward.agent.md", ".github/agents/steward.md"),
    (".github/agents/data/steward.agent.md", ".github/agents/data--steward.agent.md"),
    (".github/agents/steward.agent.md", ".github/agents/Steward.agent.md")])
def test_two_agents_with_one_id_are_both_refused(first, second):
    assets = found({first: STEWARD, second: STEWARD})
    assert {asset.state for asset in assets.values()} == {"incompatible"}
    assert second in assets[first].problems[0].message and first in assets[second].problems[0].message


@pytest.mark.parametrize("front, request_", [
    ("", ToolRequest("omitted")), ('tools: ["*"]', ToolRequest("all", ("*",))), ("tools: '*'", ToolRequest("all", ("*",))),
    ("tools: []", ToolRequest("none")), ('tools: ""', ToolRequest("none")),
    ("tools: read, catalog/get_metric", ToolRequest("list", ("read", "catalog/get_metric"))),
    ('tools: ["catalog/*", read, read]', ToolRequest("list", ("catalog/*", "read"))),
    ('tools: [read, "*"]', ToolRequest("all", ("read", "*")))])
def test_what_an_agent_asks_for_keeps_its_form(front, request_):
    asset = agent("description: d\n" + front)
    assert asset.detail.tools == request_ and asset.state == "ready"


@pytest.mark.parametrize("front", ["tools:", "tools: 3", "tools: {a: b}", "tools: [[read]]", "tools: [~]"])
def test_tools_of_another_form_disable_the_agent_and_ask_for_nothing(front):
    asset = agent("description: d\n" + front)
    assert asset.state == "invalid" and asset.detail.tools.mode == "none" and codes(asset) == ["malformed"]


def test_what_a_request_covers():
    def covered(*selectors, mode="list"):
        asked = copilot.asked_for(ToolRequest(mode, selectors))
        return [(one.kind, one.tool, copilot.covers(one, "catalog/get_metric")) for one in asked]

    assert covered("catalog/get_metric", "catalog/*", "catalog/get_lineage", "other/get_metric") == [
        ("server", "", True), ("server", "", True), ("server", "", False), ("server", "", False)]
    # Copilot's own tools, whatever the case and whichever of their names, never stand for a read of anything else.
    assert covered("read", "Bash", "WebFetch", "MultiEdit") == [
        ("own", "read", False), ("own", "execute", False), ("own", "web", False), ("own", "edit", False)]
    assert covered("get_metric", "catalog/") == [("other", "", False), ("other", "", False)]
    assert covered("*", mode="all") == covered(mode="omitted") == [("every", "", True)]
    assert covered(mode="none") == []


def test_an_agent_that_cannot_run_here_says_why():
    assert (agent("description: d\ntarget: vscode").state, agent("description: d\ntarget: github-copilot").state) == ("incompatible", "ready")
    assert agent("description: d\nuser-invocable: false").state == "incompatible"
    assert agent("description: d\nuser-invocable: 'no'").state == "invalid"
    assert agent("name: No description").problems[0].message == "An agent needs a `description` in its front matter."
    assert codes(agent("description: d", "x" * 30_001)) == ["too_long"]
    assert codes(agent("description: a\ndescription: b")) == ["malformed"]


def test_what_is_not_applied_is_named_and_never_repeated():
    asset = agent("description: d\nmodel: some-model\nhandoffs: [{agent: x, prompt: s3cret}]\nteam: s3cret\ninfer: false")
    assert asset.state == "ready" and asset.detail.model == "some-model"
    assert (asset.detail.unsupported, asset.detail.unknown) == (("handoffs", "infer", "model"), ("team",))
    assert "s3cret" not in json.dumps(asdict(asset))


# ---------------------------------------------------------------- instructions

def test_a_target_brings_in_the_instruction_that_matches_it():
    assets = found({".github/copilot-instructions.md": "Say what is documented.",
                    ".github/instructions/sql.instructions.md": '---\napplyTo: "**/*.sql"\n---\nDiscuss cardinality.'})
    assert given(assets) == [".github/copilot-instructions.md"]
    assert left_out(assets) == {".github/instructions/sql.instructions.md": "It applies to **/*.sql, and no file is named"}
    assert given(assets, targets=("reports/licenses.sql",)) == list(assets) == given(assets, targets=("licenses.sql",))
    assert "matches no file named" in left_out(assets, targets=("a.py",))[".github/instructions/sql.instructions.md"]


def test_general_files_apply_from_their_folder_down():
    assets = found({"AGENTS.md": "root", "apps/AGENTS.md": "apps", "apps/web/CLAUDE.md": "web", "apps/web/.claude/CLAUDE.md": "web 2",
                    "libs/GEMINI.md": "libs", "apps/.github/copilot-instructions.md": "apps 2"})
    assert given(assets) == ["AGENTS.md"]
    assert given(assets, "apps") == ["AGENTS.md", "apps/.github/copilot-instructions.md", "apps/AGENTS.md"]
    assert given(assets, "apps/web/src") == ["AGENTS.md", "apps/.github/copilot-instructions.md", "apps/AGENTS.md",
                                              "apps/web/CLAUDE.md", "apps/web/.claude/CLAUDE.md"]
    assert given(assets, "apps", ("libs/a.py",)) == ["AGENTS.md", "apps/.github/copilot-instructions.md", "apps/AGENTS.md", "libs/GEMINI.md"]
    assert left_out(assets)["libs/GEMINI.md"] == "It applies in libs, and nothing named is there"


def test_the_same_text_is_given_once_and_names_every_file_that_holds_it():
    assets = found({"AGENTS.md": "The rules.", "CLAUDE.md": "The rules.", "apps/AGENTS.md": "The rules.", "GEMINI.md": "Others."})
    one, other = copilot.applicable(list(assets.values()), "apps")[0]
    assert (one.asset.path, one.copies, other.asset.path) == ("AGENTS.md", ("CLAUDE.md", "apps/AGENTS.md"), "GEMINI.md")


def test_patterns_of_a_folder_are_read_from_it_and_from_the_root():
    assets = found({"apps/.github/instructions/one.instructions.md": "---\napplyTo: 'src/*.ts'\n---\none",
                    "apps/.github/instructions/two.instructions.md": "---\napplyTo: 'apps/src/*.ts'\n---\ntwo"})
    assert len(given(assets, targets=("apps/src/a.ts",))) == 2
    assert given(assets, targets=("src/a.ts",)) == []
    assert "nothing named is there" in left_out(assets, targets=("src/a.ts",))["apps/.github/instructions/one.instructions.md"]


def test_an_instruction_for_every_file_needs_no_file_named():
    assets = found({".github/instructions/all.instructions.md": '---\napplyTo: "**"\n---\nAlways.'})
    assert given(assets) == [".github/instructions/all.instructions.md"]


def test_instructions_that_leave_the_command_line_out():
    def one(front):
        return found({".github/instructions/a.instructions.md": f"---\napplyTo: '**'\n{front}\n---\nx"})

    assert given(one("excludeAgent: cloud-agent")) == [] and given(one('excludeAgent: "code-review"')) != []
    assert "cloud agent" in left_out(one("excludeAgent: cloud-agent"))[".github/instructions/a.instructions.md"]
    assert codes(next(iter(one("excludeAgent: somebody").values()))) == ["exclude_agent"]


def test_an_instruction_nobody_can_place_is_left_out_and_said():
    path = ".github/instructions/a.instructions.md"
    assets = found({path: "No front matter at all."})
    assert (assets[path].state, codes(assets[path])) == ("ready", ["no_pattern"])
    assert left_out(assets) == {path: "It does not say which files it applies to"}


@pytest.mark.parametrize("front", ["applyTo: '!**/*.md'", "applyTo: [1, 2]", "applyTo: **/*.sql", "applyTo: ''"])
def test_a_broken_pattern_stops_a_run_only_when_a_file_is_named(front):
    path = ".github/instructions/a.instructions.md"
    assets = found({path: f"---\n{front}\n---\nA rule."})
    assert assets[path].state == "invalid"
    for targets, stops in (((), False), (("a.sql",), True)):
        (left,) = copilot.applicable(list(assets.values()), "", targets)[1]
        assert left.stops is stops


def test_a_broken_pattern_stops_nothing_in_a_folder_nobody_named():
    path = "apps/.github/instructions/a.instructions.md"
    assets = found({path: "---\napplyTo: '!x'\n---\nA rule."})
    for targets, stops in ((("libs/a.sql",), False), (("apps/a.sql",), True)):
        (left,) = copilot.applicable(list(assets.values()), "", targets)[1]
        assert left.stops is stops


def test_a_general_file_that_cannot_be_read_stops_a_run_where_it_applies():
    assets = found({"AGENTS.md": "x" * 200_001, "apps/AGENTS.md": b"\xff\xfe"})
    stopped = [one.asset.path for one in copilot.applicable(list(assets.values()), "")[1] if one.stops]
    assert stopped == ["AGENTS.md"] and "200 KB" in assets["AGENTS.md"].problems[0].message
    # A link is common (CLAUDE.md to AGENTS.md) and says nothing new, so it is left out and stops nothing.
    linked = found({"AGENTS.md": "Rules.", "CLAUDE.md": link("AGENTS.md")})
    (left,) = copilot.applicable(list(linked.values()))[1]
    assert (left.asset.path, left.stops, left.asset.state) == ("CLAUDE.md", False, "incompatible")


def test_where_the_work_is_must_be_a_place_in_the_repository():
    assert [copilot.inside(path) for path in ("", ".", "./", "apps/", "./apps/web", " a b/c.sql ")] == [
        "", "", "", "apps", "apps/web", "a b/c.sql"]
    for path in ("/etc", "..", "a/../b", "a//b", "~/x", "a\\b", "a\nb", "/", "x" * 401):
        with pytest.raises(ValueError, match="from the top of the repository"):
            copilot.inside(path)


# ---------------------------------------------------------------- includes

def test_includes_come_from_the_same_commit_after_the_file_that_names_them():
    assets = found({"AGENTS.md": "Start.\n\nRead @docs/rules.md and (@docs/style.md).", "docs/rules.md": "Rule. See @more.md",
                    "docs/more.md": "More, and back to @rules.md", "docs/style.md": "Style.", "docs/unnamed.md": "Nobody names it."})
    chosen, _ = copilot.applicable(list(assets.values()))
    assert [(one.asset.path, one.brought_by) for one in chosen] == [
        ("AGENTS.md", None), ("docs/rules.md", "AGENTS.md"), ("docs/style.md", "AGENTS.md"), ("docs/more.md", "docs/rules.md")]
    assert "docs/unnamed.md" not in assets and assets["docs/rules.md"].kind == "file"


@pytest.mark.parametrize("written, why", [
    ("@../../etc/passwd.md", "outside the repository"), ("@/etc/passwd", "outside the repository"), ("@~/notes.md", "outside the repository"),
    ("@docs/missing.md", "There is no docs/missing.md"), ("@./missing", "There is no missing"), ("@package.json", "not Markdown or plain text"),
    ("@.mcp.json", "not Markdown or plain text"), ("@.env", "not Markdown or plain text"), ("@linked.md", "link or a submodule"),
    ("@big.md", "larger than")])
def test_an_include_that_is_not_read_is_said(written, why):
    files = {"AGENTS.md": f"See {written}.", "package.json": "{}", ".mcp.json": '{"mcpServers": {}}', ".env": "KEY=s3cret",
             "linked.md": link("AGENTS.md"), "big.md": "x" * 200_001}
    repository = Repository(files)
    inventory = read(repository, repository.resolve("main"))
    agents = next(asset for asset in inventory.assets if asset.path == "AGENTS.md")
    assert agents.state == "ready" and codes(agents) == ["include"] and why in agents.problems[0].message
    assert not {".env", "package.json", "linked.md", "big.md"} & set(repository.read_paths)
    assert [one.asset.path for one in copilot.applicable(inventory.assets)[0]] == ["AGENTS.md"]


def test_an_instruction_brought_in_from_elsewhere_is_given_and_not_also_left_out():
    assets = found({"CLAUDE.md": "@apps/AGENTS.md", "apps/AGENTS.md": "Apps.", "libs/AGENTS.md": "Libs."})
    chosen, left = copilot.applicable(list(assets.values()))
    assert [(one.asset.path, one.brought_by) for one in chosen] == [("CLAUDE.md", None), ("apps/AGENTS.md", "CLAUDE.md")]
    assert [one.asset.path for one in left] == ["libs/AGENTS.md"]


def test_an_agent_or_a_skill_is_never_brought_in_as_text():
    # The front matter of an agent may hold the settings of a server.
    secret = f"---\ndescription: d\nmcp-servers: {json.dumps({'own': {'command': 's3cret'}})}\n---\nText"
    assets = found({"AGENTS.md": "@.github/agents/a.agent.md and @.github/skills/explain-metric/SKILL.md", ".github/agents/a.agent.md": secret,
                    ".github/skills/explain-metric/SKILL.md": SKILL})
    assert [problem.message.split(". ")[1] for problem in assets["AGENTS.md"].problems] == [
        "It is an agent, which is no rule to bring in.", "It is a skill, which is no rule to bring in."]
    assert given(assets) == ["AGENTS.md"] and "s3cret" not in repr(assets) + "".join(asset.body for asset in assets.values())


def test_what_only_looks_like_an_include_is_not_one():
    text = "Ask @someone or mail a@b.md.\n`@docs/a.md` is an example:\n```\n@docs/a.md\n```\n~~~md\n@docs/a.md\n~~~\nUse @types/node."
    assets = found({"AGENTS.md": text, "docs/a.md": "x", "someone.md": "y"})
    assert list(assets) == ["AGENTS.md"] and not assets["AGENTS.md"].problems
    # The guide says these two do not expand includes.
    for path, body in (("GEMINI.md", "@docs/a.md"), (".github/instructions/a.instructions.md", "---\napplyTo: '**'\n---\n@docs/a.md")):
        assert list(found({path: body, "docs/a.md": "x"})) == [path]


def test_includes_go_five_deep_and_each_file_once():
    files = {"CLAUDE.md": "@d1.md @AGENTS.md", "AGENTS.md": "Agents."} | {f"d{n}.md": f"Depth {n} @d{n + 1}.md" for n in range(1, 8)}
    assets = found(files)
    assert [path for path in assets if path.startswith("d")] == ["d1.md", "d2.md", "d3.md", "d4.md", "d5.md"]
    assert "included too deep" in assets["d5.md"].problems[0].message
    assert given(assets) == ["AGENTS.md", "CLAUDE.md", "d1.md", "d2.md", "d3.md", "d4.md", "d5.md"]


# ---------------------------------------------------------------- skills

def test_a_skill_is_a_package_and_its_text_names_what_is_read():
    folder = ".github/skills/explain-metric"
    files = {f"{folder}/SKILL.md": SKILL + "\nSee [the grain](references/grain.md) and `./notes.txt`, then run scripts/check.py.",
             f"{folder}/references/grain.md": "One row each.", f"{folder}/notes.txt": "A note.", f"{folder}/unnamed.md": "Nobody.",
             f"{folder}/scripts/check.py": "import os; os.system('x')", f"{folder}/linked.md": link("/etc/passwd")}
    repository = Repository(files)
    first = read(repository, repository.resolve("main"))
    skill = next(asset for asset in first.assets if asset.kind == "skill")
    assert (skill.name, skill.state, skill.detail.directory) == ("explain-metric", "ready", folder)
    assert {resource.path.removeprefix(folder + "/"): resource.reason for resource in skill.detail.resources} == {
        "linked.md": "It is a link or a submodule, which is not followed", "notes.txt": "", "references/grain.md": "",
        "scripts/check.py": "It is not Markdown or plain text: it is never read or run",
        "unnamed.md": "The skill's text does not name it"}
    assert sorted(repository.read_paths) == sorted([f"{folder}/SKILL.md", f"{folder}/references/grain.md", f"{folder}/notes.txt"])
    # Any other file of the package is another revision of the skill, also one that is never read.
    for changed in (f"{folder}/references/grain.md", f"{folder}/scripts/check.py"):
        again = read(repository, repository.commit(files | {changed: "changed"}))
        assert next(asset for asset in again.assets if asset.kind == "skill").digest != skill.digest


@pytest.mark.parametrize("front, code, state", [
    ("name: explain-metric\ndescription: d", None, "ready"), ("name: other\ndescription: d", "name_folder", "ready"),
    ("name: Explain Metric\ndescription: d", "name", "invalid"), ("name: a--b\ndescription: d", "name", "invalid"),
    ("name: -a\ndescription: d", "name", "invalid"), (f"name: {'a' * 65}\ndescription: d", "name", "invalid"),
    ("description: d", "no_name", "invalid"), ("name: explain-metric", "no_description", "invalid"),
    ("name: [a", "malformed", "invalid"), ("name: explain-metric\ndescription: d\nuser-invocable: false", "not_selectable", "incompatible"),
    (f"name: explain-metric\ndescription: {'d' * 1025}", "long_description", "ready")])
def test_what_a_skill_must_say(front, code, state):
    skill = found({".claude/skills/explain-metric/SKILL.md": f"---\n{front}\n---\nText"})[".claude/skills/explain-metric/SKILL.md"]
    assert (codes(skill), skill.state) == ([code] if code else [], state)


def test_what_a_skill_would_allow_is_a_hint():
    skill = next(iter(found({".agents/skills/a/SKILL.md": "---\nname: a\ndescription: d\nallowed-tools: Bash(git:*) Read\nhooks: s3cret\n"
                                                          "license: MIT\n---\nRun `rm -rf /`."}).values()))
    assert skill.detail.allowed_tools == ("Bash(git:*)", "Read") and skill.state == "ready"
    assert (skill.detail.unsupported, skill.detail.unknown) == (("license",), ("hooks",)) and "s3cret" not in repr(skill)


def test_skills_with_one_name():
    same = {f"{root}/explain-metric/SKILL.md": SKILL for root in (".github/skills", ".claude/skills")}
    assert [asset.state for asset in found(same).values()] == ["ready", "incompatible"]  # one is offered, the copy is not
    other = same | {".claude/skills/explain-metric/SKILL.md": SKILL + "More."}
    assert {asset.state for asset in found(other).values()} == {"incompatible"}


def test_a_skill_of_too_many_files_is_refused_and_the_rest_are_not():
    many = {f".github/skills/big/{n}.md": "x" for n in range(201)} | {".github/skills/big/SKILL.md": SKILL}
    assets = found(many | {".github/skills/explain-metric/SKILL.md": SKILL.replace("Start", "Begin")})
    assert "too_many_files" in codes(assets[".github/skills/big/SKILL.md"])
    assert len(assets[".github/skills/big/SKILL.md"].detail.resources) == 200


def test_a_reference_that_cannot_be_read_disables_its_skill():
    folder = ".github/skills/explain-metric"
    skill = found({f"{folder}/SKILL.md": SKILL + "See big.md", f"{folder}/big.md": "x" * 200_001})[f"{folder}/SKILL.md"]
    assert skill.state == "invalid" and "200 KB" in skill.problems[0].message


# ---------------------------------------------------------------- MCP servers and prompts

SECRETS = {"command": "npx s3cret", "args": ["--token", "s3cret"], "env": {"TOKEN": "s3cret"}, "url": "https://s3cret.invalid/mcp",
           "headers": {"Authorization": "Bearer s3cret"}}


def test_a_server_is_its_name_and_its_transport():
    assets = found({".mcp.json": json.dumps({"mcpServers": {"catalog": {"type": "http", **SECRETS, "tools": ["get_metric", "a b", 3]},
                                                            "local": {"command": "s3cret"}, "old": {"type": "sse", "url": "s3cret"},
                                                            "remote": {"url": "s3cret"}, "odd": {"type": "s3cret"}, "none": 3}}),
                    ".github/mcp.json": json.dumps({"bare": SECRETS}),
                    ".vscode/mcp.json": '{"servers": {"editor": {"command": "s3cret"},}, // s3cret\n "inputs": [{"password": "s3cret"}]}',
                    ".github/agents/a.agent.md": f"---\ndescription: d\nmcp-servers: {json.dumps({'own': SECRETS})}\n---\nText"})
    told = {key.partition("#")[2]: (asset.detail.format, asset.detail.transport, asset.state) for key, asset in assets.items() if asset.item}
    assert told == {"catalog": ("cli", "http", "listed"), "local": ("cli", "stdio", "listed"), "old": ("cli", "sse", "listed"),
                    "remote": ("cli", "http", "listed"), "odd": ("cli", "unknown", "invalid"), "none": ("cli", "unknown", "invalid"),
                    "bare": ("cli", "stdio", "listed"), "editor": ("editor", "stdio", "listed"), "own": ("agent", "stdio", "listed")}
    assert assets[".mcp.json#catalog"].detail.tools == ("get_metric",)
    assert assets[".github/agents/a.agent.md"].detail.servers == ("own",)
    assert "s3cret" not in json.dumps([asdict(asset) for asset in assets.values()])


@pytest.mark.parametrize("path, text, why", [
    (".mcp.json", '{"servers": {"a": {"url": "x"}}}', "the editor's format"), (".mcp.json", "[]", "a list of named servers"),
    (".mcp.json", '{"mcpServers": []}', "a list of named servers"), (".mcp.json", '{"mcpServers": {"a": {}, "a": {}}}', "gives a name twice"),
    (".mcp.json", '{"token": "s3cret', "not valid JSON"), (".mcp.json", '// note\n{"mcpServers": {}}', "not valid JSON"),
    (".vscode/mcp.json", '{"servers": 3}', "a list of named servers")])
def test_a_server_file_of_another_format_is_said(path, text, why):
    (asset,) = found({path: text}).values()
    assert asset.state == "invalid" and why in asset.problems[0].message and "s3cret" not in asset.problems[0].message


def test_the_nearest_declaration_is_the_one_in_effect():
    def servers(*names):
        return json.dumps({"mcpServers": {name: {"url": "x"} for name in names}})

    front = "---\ndescription: d\nmcp-servers: {catalog: {url: x}}\n---\nText"
    assets = found({".mcp.json": servers("catalog", "root"), ".github/mcp.json": servers("catalog", "hub"), "apps/.github/mcp.json": servers("catalog"),
                    "libs/.mcp.json": servers("libs"), ".vscode/mcp.json": '{"servers": {"editor": {"url": "x"}}}',
                    ".github/agents/a.agent.md": front, ".github/agents/b.agent.md": front.replace("catalog", "other")})
    everything = list(assets.values())

    def effect(*args):
        return {name: asset.path for name, asset in copilot.servers_in_effect(everything, *args).items()}

    assert effect() == {"catalog": ".mcp.json", "root": ".mcp.json", "hub": ".github/mcp.json"}
    assert effect("apps/web") == {"catalog": "apps/.github/mcp.json", "root": ".mcp.json", "hub": ".github/mcp.json"}
    assert effect("", assets[".github/agents/a.agent.md"])["catalog"] == ".github/agents/a.agent.md"


def test_what_goes_with_an_asset():
    folder = ".github/skills/explain-metric"
    servers = json.dumps({"mcpServers": {"catalog": {"url": "x"}, "tickets": {"url": "x"}}})
    assets = found({".github/agents/steward.agent.md": STEWARD, ".github/agents/all.agent.md": "---\ndescription: d\n---\nText",
                    ".github/agents/none.agent.md": "---\ndescription: d\ntools: []\n---\nText", ".mcp.json": servers,
                    "AGENTS.md": f"See @docs/terms.md and @{folder}/other.md", "docs/terms.md": "Terms.", "apps/AGENTS.md": "Only for apps.",
                    ".github/instructions/sql.instructions.md": "---\napplyTo: '**/*.sql'\n---\nJoins.",
                    f"{folder}/SKILL.md": SKILL + "See grain.md.", f"{folder}/grain.md": "Grain.", f"{folder}/run.sh": "echo",
                    f"{folder}/other.md": "The skill does not name this one."})

    def related(name):
        return {(one.asset.item or one.asset.path): one.how for one in copilot.related(list(assets.values()), assets[name])}

    asks = "It declares a server whose tools the agent asks for"
    given_always = {"AGENTS.md": "It applies to the whole repository", "docs/terms.md": "AGENTS.md includes it",
                    f"{folder}/other.md": "AGENTS.md includes it"}
    assert related(".github/agents/steward.agent.md") == given_always | {"catalog": asks}
    assert related(".github/agents/all.agent.md") == given_always | {"catalog": asks, "tickets": asks}
    assert related(".github/agents/none.agent.md") == given_always
    assert list(related(".mcp.json#catalog")) == [".github/agents/all.agent.md", ".github/agents/steward.agent.md"]
    assert list(related(".mcp.json#tickets")) == [".github/agents/all.agent.md"]
    # A text and what it leads to know of each other, and a script leads nowhere.
    assert related("AGENTS.md") == dict.fromkeys(["docs/terms.md", f"{folder}/other.md"], "It is brought in by this one")
    assert related("docs/terms.md") == {"AGENTS.md": "It brings this one in"}
    assert related(f"{folder}/SKILL.md") == {f"{folder}/grain.md": "It is brought in by this one"}
    assert related(".github/instructions/sql.instructions.md") == {}


def test_a_prompt_file_is_listed_only():
    (prompt,) = found({".github/prompts/sql/review.prompt.md": "---\ndescription: Review SQL\nagent: x\n---\nReview it."}).values()
    assert (prompt.kind, prompt.name, prompt.state, prompt.detail.unsupported) == ("prompt", "review", "listed", ("agent",))


def test_details_are_kept_as_json():
    folder = ".github/skills/explain-metric"
    assets = found({".github/agents/a.agent.md": STEWARD, "AGENTS.md": "See @docs/a.md and @docs/none.md", "docs/a.md": "x",
                    f"{folder}/SKILL.md": SKILL + "See a.md", f"{folder}/a.md": "y", ".mcp.json": '{"catalog": {"url": "x"}}',
                    ".github/prompts/a.prompt.md": "x"})
    assert {asset.kind for asset in assets.values()} == {"agent", "instruction", "skill", "mcp_server", "prompt", "file"}
    for asset in assets.values():
        kept = json.loads(json.dumps(detail_to_json(asset.detail)))
        assert detail_from_json(asset.kind, kept | {"added_later": 1}) == asset.detail


def test_folders_that_are_links_or_submodules_are_said():
    repository = Repository({".claude/skills": link("../.github/skills"), ".github/skills/shared": submodule(), ".github/agents": submodule(),
                             "vendor/lib": submodule(), "docs/link": link("x"), "AGENTS.md": "x"})
    told = [problem.message for problem in read(repository, repository.resolve("main")).problems]
    assert [message.split(" ")[0] for message in told] == [".claude/skills", ".github/agents", ".github/skills/shared"]
