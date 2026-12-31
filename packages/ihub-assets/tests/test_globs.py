"""Which files a pattern matches. The first table is the one of GitHub's guide to `applyTo`."""
import time

import pytest

from ihub_assets import globs


@pytest.mark.parametrize("pattern, matched, others", [
    ("*", ["a.py"], ["src/a.py"]),
    ("**", ["a.py", "src/deep/a.py"], []),
    ("**/*", ["a.py", "src/deep/a.py"], []),
    ("*.py", ["a.py"], ["src/a.py", "a.pyc"]),
    ("**/*.py", ["a.py", "src/a.py", "src/deep/a.py"], ["a.txt"]),
    ("src/*.py", ["src/a.py"], ["a.py", "src/deep/a.py"]),
    ("src/**/*.py", ["src/a.py", "src/deep/er/a.py"], ["a.py", "other/src/a.py"]),
    ("**/subdir/**/*.py", ["subdir/a.py", "subdir/nested/b.py", "parent/subdir/c.py", "deep/parent/subdir/n/d.py"], ["a.py"]),
    ("src/**", ["src/a", "src/b/c"], ["src", "lib/src/a"]),
    ("src/", ["src/a", "src/b/c"], ["srcs/a"]),
    ("/reports/*.sql", ["reports/a.sql"], ["x/reports/a.sql"]),
    ("**/*.{sql,ddl}", ["a.sql", "b/c.ddl"], ["a.py"]),
    ("{src,test/{unit,e2e}}/*.ts", ["src/a.ts", "test/unit/b.ts", "test/e2e/c.ts"], ["test/a.ts"]),
    ("a?c.txt", ["abc.txt"], ["ac.txt", "a/c.txt"]),
    ("[a-c]x[!0-9]", ["axz", "cxz"], ["dxz", "ax1"]),
    ("[]x]a[-b]", ["]a-", "xab"], ["aa-", "xac"]),
    ("**/a*/b", ["a/b", "x/a1/b"], ["b", "a/c/b", "a/b/c"]),
    ("[", ["["], ["a"]),
    ("a*b*c", ["abc", "aXbYc", "abbc"], ["ab", "acb"]),
    ("Makefile", ["Makefile"], ["src/Makefile", "makefile"]),
])
def test_patterns(pattern, matched, others):
    assert [path for path in matched + others if globs.Pattern(pattern).matches(path)] == matched


def test_a_list_is_split_outside_braces():
    assert globs.split(" **/*.{ts,tsx} , src/**,, ") == ["**/*.{ts,tsx}", "src/**"]


def test_every_file():
    assert [p for p in ("**", "**/*", "**/**", "*", "**/*.*", "src/**", "{**,*}") if globs.Pattern(p).every_file] == ["**", "**/*", "**/**"]


@pytest.mark.parametrize("pattern", ["!**/*.md", "../*.md", "a\\b", "{a,b", "a}", "/", "{a,b}" * 7, "x" * 500])
def test_what_has_no_defined_meaning_is_refused(pattern):
    with pytest.raises(globs.Unsupported):
        globs.Pattern(pattern)


def test_a_pattern_says_how_many_it_stands_for():
    assert [globs.Pattern(p).choices for p in ("*.sql", "**/*.{sql,ddl}", "{a,b}/{c,{d,e}}", "{a,b}" * 6)] == [1, 2, 6, 64]


def test_no_pattern_makes_matching_slow():
    many = "{" + ",".join("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_") + "}"
    began = time.monotonic()
    for pattern, path in (("*a" * 150 + "b", "a" * 400), ("**/*a*" * 60 + "/b", "/".join("a" * 200)),
                          ("[a-z]*" * 60 + "0", "a" * 400), ("{a,b}{a,b}{a,b}{a,b}{a,b}*", "a" * 400),
                          (f"**/*[{'abcdefghi_.' * 23}]~{many}", "a" * 400), (f"*{'a' * 250}{many}", "a" * 400)):
        for _ in range(10):
            globs.Pattern(pattern).matches(path)
    assert time.monotonic() - began < 2
