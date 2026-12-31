"""Reading a repository from GitHub (`catalog_api.github`), on a stand-in for its REST API. None reaches GitHub."""
from contextlib import suppress
from datetime import UTC, datetime, timedelta
import json
import socket
import ssl
import sys
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import httpx
import pytest

from catalog_api import github, outbound
from catalog_api.testing import TOKEN, GitHub
from ihub_assets import Limits, SourceError, read
from ihub_assets.testing import Repository, link, submodule

ADDRESS = github.address("https://github.example.com/data/agent-files")
FILES = {"AGENTS.md": "Root.", "apps/web/AGENTS.md": "Web.", "apps/web/src/a/b/AGENTS.md": "Deep.", "docs/x.md": "X.",
         "lib": submodule(), "CLAUDE.md": link("AGENTS.md"), ".github/skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\nText"}


@pytest.fixture(autouse=True)
def fresh_catalog():
    """Nothing here reads the catalog, so none is seeded for these tests."""


@pytest.fixture
def hub(monkeypatch):
    """A stand-in with one repository, which the client is signed in to."""
    monkeypatch.setenv(github.TOKEN, TOKEN)
    monkeypatch.setattr(github, "_sleep", lambda seconds: None)
    made = GitHub({ADDRESS.id: Repository(FILES)})
    github.use_transport(httpx.MockTransport(made))
    yield made
    github.use_transport(None)
    github.use_gh(None)


# ---------------------------------------------------------------- the address

@pytest.mark.parametrize("written, id_, api", [
    ("https://github.example.com/Data/Agent-Files", "github.example.com/data/agent-files", "https://github.example.com/api/v3/repos/Data/Agent-Files"),
    ("https://GitHub.com/data/x.git", "github.com/data/x", "https://api.github.com/repos/data/x"),
    (" https://team.ghe.com/data/x/ ", "team.ghe.com/data/x", "https://api.team.ghe.com/repos/data/x")])
def test_an_address_names_a_repository_and_the_api_of_its_server(written, id_, api):
    found = github.address(written)
    assert (found.id, found.api) == (id_, api)


@pytest.mark.parametrize("written", [
    "", "github.example.com/data/x", "http://github.example.com/data/x", "https://user:s3cret@github.example.com/data/x",
    "https://s3cret@github.example.com/data/x", "https://github.example.com/data", "https://github.example.com/data/x/tree/s3cret",
    "https://github.example.com/data/x?token=s3cret", "https://github.example.com/data/x#s3cret", "https://github.example.com/../x",
    "https://github.example.com/data/..", "https://[s3cret/data/x", "git@github.example.com:data/x.git", "file:///etc/passwd",
    "https://github.example.com/data/x%2Fs3cret", "https://exa mple.com/data/x"])
def test_an_address_of_another_form_is_refused_and_not_repeated(written):
    with pytest.raises(ValueError, match="is written like https://github.example.com/owner/name") as refused:
        github.address(written)
    assert "s3cret" not in str(refused.value)


def test_the_page_of_a_file_is_of_its_commit():
    assert ADDRESS.file("c" * 40, "docs/a b#1.md") == f"https://github.example.com/data/agent-files/blob/{'c' * 40}/docs/a%20b%231.md"


# ---------------------------------------------------------------- the sign-in

def test_the_token_of_the_setting_comes_first(hub, monkeypatch):
    github.use_gh(lambda host: pytest.fail("asked for another sign-in"))
    assert github.sign_in("github.example.com").token == TOKEN and TOKEN not in repr(github.sign_in("github.example.com"))
    for held in ("two words", "line\nbreak", "é" * 20, "x" * 2_000):
        monkeypatch.setenv(github.TOKEN, held)
        with pytest.raises(SourceError, match="does not hold a token") as refused:
            github.sign_in("github.example.com")
        assert held not in str(refused.value)


def test_a_person_s_own_machine_uses_the_sign_in_gh_keeps(hub, monkeypatch):
    monkeypatch.setenv(github.TOKEN, "")
    asked = []
    github.use_gh(lambda host: asked.append(host) or TOKEN)
    with github.Client(ADDRESS) as client:
        assert client.resolve("main") and client.resolve("main")
    assert asked == ["github.example.com"]  # once for a reading
    github.use_gh(lambda host: "")
    with pytest.raises(SourceError, match="gh auth login --hostname github.example.com") as missing:
        github.Client(ADDRESS)
    assert missing.value.kind == "no_sign_in"


def test_a_shared_server_never_uses_the_sign_in_of_its_own_account(hub, monkeypatch):
    monkeypatch.setenv(github.TOKEN, "")
    monkeypatch.setenv("CATALOG_IDENTITY_MODE", "trusted_proxy")
    github.use_gh(lambda host: pytest.fail("asked the server's own account"))
    with pytest.raises(SourceError, match="CATALOG_GITHUB_TOKEN is not set"):
        github.sign_in("github.example.com")


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """Puts a program of this test in the place of `gh`, given what it does. Its arguments are `sys.argv[1:]`."""
    def made(does: str) -> None:
        program = tmp_path / "gh"
        program.write_text(f"#!{sys.executable}\nimport pathlib, sys, time\nhere = pathlib.Path({str(tmp_path)!r})\n{does}\n", encoding="utf-8")
        program.chmod(0o755)
        monkeypatch.setattr(github.shutil, "which", lambda name: str(program) if name == "gh" else None)

    monkeypatch.setattr(github.scratch, "testing", lambda: False)
    return made


def test_gh_is_asked_for_the_sign_in_of_one_server_and_its_words_are_not_repeated(gh, tmp_path, monkeypatch):
    gh("(here / 'asked').write_text(repr((sys.argv[1:], sys.stdin.read())))\nprint('gho_fixture')\nprint('This token will expire', file=sys.stderr)")
    assert github._ask_gh("github.example.com") == "gho_fixture"
    assert (tmp_path / "asked").read_text() == repr((["auth", "token", "--hostname", "github.example.com"], ""))
    gh("print('s3cret'); print('s3cret', file=sys.stderr); sys.exit(1)")
    assert github._ask_gh("github.example.com") == ""
    gh("sys.stdout.buffer.write(b's3cret\\xff')")
    with pytest.raises(SourceError, match="did not answer") as refused:
        github._ask_gh("github.example.com")
    assert "s3cret" not in str(refused.value)
    monkeypatch.setattr(github.shutil, "which", lambda name: "/nowhere/gh")
    with pytest.raises(SourceError, match="did not answer"):
        github._ask_gh("github.example.com")
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    with pytest.raises(SourceError, match="is not installed"):
        github._ask_gh("github.example.com")


def test_a_gh_that_takes_too_long_is_left_to_finish(gh, tmp_path, monkeypatch):
    """It may be renewing the sign-in, and one that is stopped halfway through that loses it."""
    monkeypatch.setattr(github, "REQUEST_S", 0.3)
    gh("(here / 'started').touch(); time.sleep(1); (here / 'renewed').touch(); print('gho_fixture')")
    with pytest.raises(SourceError, match="did not answer in time") as late:
        github._ask_gh("github.example.com")
    assert late.value.kind == "no_sign_in" and not (tmp_path / "renewed").exists()
    until = time.monotonic() + 20
    while not (tmp_path / "renewed").exists() and time.monotonic() < until:
        time.sleep(0.05)
    assert (tmp_path / "renewed").exists()


def test_a_test_asks_neither_this_machine_s_sign_in_nor_github(monkeypatch):
    monkeypatch.setattr(github.subprocess, "Popen", lambda *_, **__: pytest.fail("ran gh"))
    monkeypatch.setenv(github.TOKEN, "")
    with pytest.raises(SourceError, match="A test asks a stand-in"):
        github.sign_in("github.example.com")
    monkeypatch.setenv(github.TOKEN, TOKEN)
    with pytest.raises(SourceError, match="A test reads a stand-in"):
        github.Client(ADDRESS)


# ---------------------------------------------------------------- reading

def whole(client, commit):
    return sorted((entry.path, entry.mode, entry.digest, entry.size) for entry in client.tree(commit))


def test_a_repository_is_read_from_one_commit(hub):
    held = hub.repositories[ADDRESS.id]
    first = held.branches["main"]
    with github.Client(ADDRESS) as client:
        assert client.resolve("main") == first
        held.commit(FILES | {"AGENTS.md": "Changed."})
        inventory = read(client, first)
        assert whole(client, first) == sorted((e.path, e.mode, e.digest, e.size) for e in held.commits[first])
    assert {asset.path: (asset.body, asset.state) for asset in inventory.assets if "/" not in asset.path} == {
        "AGENTS.md": ("Root.", "ready"), "CLAUDE.md": ("", "incompatible")}
    # Only what was needed: the tree once, and one blob for each file that is read.
    assert hub.asked[:2] == ["git/ref/heads/main", f"git/trees/{first}"]
    assert len([path for path in hub.asked if path.startswith("git/blobs/")]) == 4


def test_a_branch_with_a_folder_in_its_name(hub):
    commit = hub.repositories[ADDRESS.id].commit(FILES, "team/skills#2")
    with github.Client(ADDRESS) as client:
        assert client.resolve("team/skills#2") == commit
        with pytest.raises(SourceError, match="no branch `gone`") as missing:
            client.resolve("gone")
    assert missing.value.kind == "not_found"


@pytest.mark.parametrize("answer", [
    # A shorter name can also be that of another branch, whose own name starts with `heads/`, or of a tag.
    {"ref": "refs/heads/heads/main", "object": {"type": "commit", "sha": "a" * 40}}, {"ref": "refs/tags/main", "object": {"type": "commit", "sha": "a" * 40}},
    {"ref": "refs/heads/main", "object": {"type": "tag", "sha": "a" * 40}}, {"ref": "refs/heads/main", "object": {"type": "commit", "sha": "../x"}},
    {"ref": "refs/heads/main", "object": {"type": "commit"}}, {"ref": "refs/heads/main"}, {"ref": "refs/heads/main", "object": []}, {}, []])
def test_only_the_branch_asked_for_is_taken(hub, answer):
    answering(hub, httpx.Response(200, json=answer))
    with github.Client(ADDRESS) as client, pytest.raises(SourceError) as refused:
        client.resolve("main")
    assert refused.value.kind == "bad_answer"


@pytest.mark.parametrize("shorten", [1, 4, 9])
def test_a_listing_that_is_cut_short_is_read_folder_by_folder(hub, shorten):
    held = hub.repositories[ADDRESS.id]
    commit = held.branches["main"]
    with github.Client(ADDRESS) as client:
        expected = whole(client, commit)
        hub.shorten = shorten
        assert whole(client, commit) == expected and len(expected) == len(FILES)


def test_a_repository_of_too_many_folders_is_refused_and_not_half_read(hub, monkeypatch):
    held = hub.repositories[ADDRESS.id]
    commit = held.commit({f"d{n}/AGENTS.md": "x" for n in range(50)})
    hub.shorten = 10
    monkeypatch.setattr(github, "TREE_REQUESTS", 40)
    with github.Client(ADDRESS) as client, pytest.raises(SourceError, match="more files than this app can list"):
        list(client.tree(commit))
    assert len(hub.asked) == 2


def answering(hub, *answers):
    """Answer the next requests with these, each a response, or an exception to raise."""
    waiting = list(answers)

    def instead(path):
        if not waiting:
            return None
        found = waiting.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    hub.instead = instead


REFUSALS = {
    "unauthorized": httpx.Response(401, json={"message": "s3cret"}),
    "sso": httpx.Response(403, headers={"X-GitHub-SSO": "required; url=https://github.example.com/s3cret"}, json={}),
    "forbidden": httpx.Response(403, json={"message": "s3cret"}),
    "not_found": httpx.Response(404, json={"message": "s3cret"}),
    "moved": httpx.Response(301, headers={"Location": "https://elsewhere.invalid/s3cret"}),
    "bad_answer": httpx.Response(418, text="s3cret")}


@pytest.mark.parametrize("kind", REFUSALS)
def test_a_refusal_is_said_in_the_app_s_own_words_and_not_tried_again(hub, kind):
    answering(hub, REFUSALS[kind])
    with github.Client(ADDRESS) as client, pytest.raises(SourceError) as refused:
        client.resolve("main")
    assert refused.value.kind == kind and len(hub.asked) == 1
    assert "s3cret" not in str(refused.value) and TOKEN not in str(refused.value)


@pytest.mark.parametrize("headers, body, said", [
    ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "in 1790 s"}, "", "30 min"), ({"retry-after": "120"}, "", "2 min"),
    ({}, "You have exceeded a secondary rate limit. s3cret", "1 min"), ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "soon"}, "", "1 min")])
@pytest.mark.parametrize("status", [403, 429])
def test_a_limit_says_when_to_come_back(hub, status, headers, body, said):
    if headers.get("x-ratelimit-reset") == "in 1790 s":
        headers = headers | {"x-ratelimit-reset": str(int(time.time()) + 1_790)}
    answering(hub, httpx.Response(status, headers=headers, text=body))
    with github.Client(ADDRESS) as client, pytest.raises(SourceError, match=said) as refused:
        client.resolve("main")
    assert refused.value.kind == "rate_limited" and "s3cret" not in str(refused.value) and len(hub.asked) == 1


def test_what_passes_is_tried_again_and_not_for_ever(hub):
    waited = []
    github._sleep = waited.append
    commit = hub.repositories[ADDRESS.id].branches["main"]
    answering(hub, httpx.Response(502), httpx.ConnectError("s3cret"))
    with github.Client(ADDRESS) as client:
        assert client.resolve("main") == commit and waited == [0.5, 2.0]
        answering(hub, httpx.Response(429, headers={"retry-after": "5"}))
        assert client.resolve("main") == commit and waited[2:] == [5]
        for problem, kind in ((httpx.ReadTimeout("s3cret"), "timeout"), (httpx.ConnectError("s3cret"), "unreachable")):
            answering(hub, *[problem] * 4)
            hub.asked.clear()
            with pytest.raises(SourceError) as refused:
                client.resolve("main")
            assert refused.value.kind == kind and "s3cret" not in str(refused.value) and len(hub.asked) == 3


@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>Sign in</html>"), httpx.Response(200, json=[]), httpx.Response(200, json={"tree": []}),
    httpx.Response(200, json={"tree": {}, "truncated": False}), httpx.Response(200, json={"tree": [{"path": "a"}], "truncated": False}),
    httpx.Response(200, json={"tree": [{"path": "a", "type": "blob", "sha": "../x", "size": 1}], "truncated": False}),
    httpx.Response(200, json={"tree": [{"path": "a", "type": "blob", "sha": "a" * 40, "size": "1"}], "truncated": False})])
def test_an_answer_that_is_not_github_s_is_refused(hub, answer):
    answering(hub, answer)
    with github.Client(ADDRESS) as client, pytest.raises(SourceError) as refused:
        list(client.tree("a" * 40))
    assert refused.value.kind == "bad_answer"


def test_a_file_is_what_its_commit_says_it_is(hub):
    held = hub.repositories[ADDRESS.id]
    entry = next(entry for entry in held.commits[held.branches["main"]] if entry.path == "AGENTS.md")
    with github.Client(ADDRESS) as client:
        assert client.read(entry, 100) == b"Root."
        held.blobs[entry.digest] = b"Rules nobody committed."
        with pytest.raises(SourceError, match="other content than its commit says"):
            client.read(entry, 100)
        held.blobs[entry.digest] = b"x" * 101
        with pytest.raises(SourceError, match="larger than its commit says"):
            client.read(entry, 100)
        held.blobs[entry.digest] = b"x" * 100_000
        with pytest.raises(SourceError, match="more than this app reads"):
            client.read(entry, 100)


def test_the_whole_reading_has_an_end(hub):
    with github.Client(ADDRESS, seconds=-1) as client, pytest.raises(SourceError) as stopped:
        client.resolve("main")
    assert stopped.value.kind == "timeout" and hub.asked == []
    hub.instead = lambda path: httpx.Response(503) if path.startswith("git/blobs") else None
    with github.Client(ADDRESS) as client, pytest.raises(SourceError, match="cannot answer now"):
        read(client, client.resolve("main"), Limits(workers=2))


@pytest.mark.parametrize("name, value, said", [
    ("IHUB_HTTP_PROXY", "ftp://user:s3cret@proxy.example.com", "IHUB_HTTP_PROXY is not the address"),
    ("IHUB_CA_BUNDLE", "/no/such/s3cret.pem", "IHUB_CA_BUNDLE names a file")])
def test_a_network_setting_that_cannot_work_is_named(monkeypatch, name, value, said):
    monkeypatch.setattr(github.scratch, "testing", lambda: False)
    monkeypatch.setenv(github.TOKEN, TOKEN)
    monkeypatch.setenv(name, value)
    with pytest.raises(SourceError, match=said) as refused:
        github.Client(ADDRESS)
    assert "s3cret" not in str(refused.value)


@pytest.fixture
def stranger(tmp_path):
    """The address of a server on this machine whose certificate no authority vouches for."""
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stranger")])
    now, held = datetime.now(UTC), tmp_path / "stranger.pem"
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                   .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    held.write_bytes(certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(held)
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def greet():
            with suppress(OSError):  # the caller hangs up once it has seen the certificate
                context.wrap_socket(listening.accept()[0], server_side=True).close()
        threading.Thread(target=greet, daemon=True).start()
        yield f"https://127.0.0.1:{listening.getsockname()[1]}/"


def test_a_certificate_that_is_not_trusted_is_told_apart_from_a_server_that_is_away(hub, stranger):
    with outbound.client(5) as client, pytest.raises(httpx.ConnectError) as shown:
        client.get(stranger)
    assert outbound.untrusted(shown.value) == "self-signed certificate"
    away = httpx.ConnectError("[Errno 111] Connection refused")
    said = {}
    for error in (shown.value, away):
        def answer(path, error=error):
            raise error
        hub.instead, hub.asked = answer, []
        with github.Client(ADDRESS) as client, pytest.raises(SourceError) as refused:
            client.resolve("main")
        said[refused.value.kind] = str(refused.value), len(hub.asked)
    assert said == {
        "untrusted": ("The certificate shown for github.example.com is not trusted here: self-signed certificate. Where a network has a "
                      "certificate authority of its own, IHUB_CA_BUNDLE names the file of its certificates.", 1),  # no use trying again
        "unreachable": ("github.example.com did not answer. Check the network of the machine that runs this app, and its proxy.", 3)}


def test_the_stand_in_answers_as_json():
    assert json.loads(GitHub({ADDRESS.id: Repository(FILES)})(httpx.Request(
        "GET", ADDRESS.api + "/git/trees/none", headers={"Authorization": f"Bearer {TOKEN}"})).text) == {"message": "Not Found"}
