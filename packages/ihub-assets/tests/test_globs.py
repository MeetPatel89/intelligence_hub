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
    ("[", ["["], ["a"]),
    ("a*b*c", ["abc", "aXbYc", "abbc"], ["ab", "acb"]),
    ("Makefile", ["Makefile"], ["src/Makefile", "makefile"]),
])
def test_patterns(pattern, matched, others):
    assert [path for path in matched + others if globs.matches(pattern, path)] == matched


def test_a_list_is_split_outside_braces():
    assert globs.split(" **/*.{ts,tsx} , src/**,, ") == ["**/*.{ts,tsx}", "src/**"]


def test_every_file():
    assert [p for p in ("**", "**/*", "**/**", "*", "**/*.*", "src/**", "{**,*}") if globs.every_file(p)] == ["**", "**/*", "**/**"]


@pytest.mark.parametrize("pattern", ["!**/*.md", "../*.md", "a\\b", "{a,b", "a}", "/", "{a,b}" * 7, "x" * 500])
def test_what_has_no_defined_meaning_is_refused(pattern):
    with pytest.raises(globs.Unsupported):
        globs.parse(pattern)


def test_no_pattern_makes_matching_slow():
    began = time.monotonic()
    for pattern, path in (("*a" * 150 + "b", "a" * 400), ("**/*a*" * 60 + "/b", "/".join("a" * 200)),
                          ("[a-z]*" * 60 + "0", "a" * 400), ("{a,b}{a,b}{a,b}{a,b}{a,b}*", "a" * 400)):
        globs.matches(pattern, path)
    assert time.monotonic() - began < 1
