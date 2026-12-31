"""The strict readers: plain data only, and no message that repeats what a file says."""
import time
import traceback

import pytest

from ihub_assets import safe


def test_front_matter_is_plain_data():
    fields, body = safe.front_matter('---\nname: Data Steward\ntools: ["a/b", c]\non: yes\nday: 2026-12-31\n'
                                     'count: 3\nshare: 0.5\nopen: true\nnothing:\nnested: {a: [1, two]}\n---\nThe text\n')
    # YAML 1.1 would read `on`, `yes` and a date as something else.
    assert fields == {"name": "Data Steward", "tools": ["a/b", "c"], "on": "yes", "day": "2026-12-31", "count": 3,
                      "share": 0.5, "open": True, "nothing": None, "nested": {"a": [1, "two"]}}
    assert body == "The text\n"
    assert safe.front_matter("No front matter\n---\n") == (None, "No front matter\n---\n")
    assert safe.front_matter("---\n---\nbody") == ({}, "body")


@pytest.mark.parametrize("text, why", [
    ("---\na: 1\na: 2\n---\n", "gives a name twice, on line 3"),
    ("---\nouter:\n  a: 1\n  a: 2\n---\n", "gives a name twice, on line 4"),
    ("---\na: &x s3cret\nb: *x\n---\n", "uses an anchor or an alias, on line 2"),
    ("---\na: !!python/object/apply:os.system [s3cret]\n---\n", "uses a tag, on line 2"),
    ("---\na: !secret s3cret\n---\n", "uses a tag, on line 2"),
    ("---\n? [s3cret]\n: 1\n---\n", "has a name that is not text"),
    ("---\n- s3cret\n---\n", "is not a list of named values"),
    ("---\nname: s3cret\n", "never closed"),
    ("---\nname: 's3cret\n---\n", "not valid YAML"),
    ("---\napplyTo: **/*.sql\n---\n", "not valid YAML, on line 2. A value that starts with * needs quotes"),
    ("---\napplyTo:\n  - **/*.sql\n---\n", "on line 3. A value that starts with * needs quotes"),
    # A character that YAML takes for the end of a line and an editor does not.
    ("---\na: 's3cret\u2028\u2028\u2028'\nb: 'x\n---\n", "not valid YAML, on line 3"),
    ("---\na: 1\nb: s3cret\x1b\n---\n", "a character that is not text, on line 3"),
    ('---\na: "s3cret\\0"\n---\n', "a character that is not text, on line 2"),
    ('---\na: "s3cret\\ud800"\n---\n', "a character that is not text, on line 2"),
    ('---\n"\\ud800": s3cret\n---\n', "a character that is not text, on line 2"),
    ('---\na: "s3cret\\U00110000"\n---\n', "not valid YAML"),
    ("---\na: " + "[" * 50 + "]" * 50 + "\n---\n", "holds too much"),
    ("---\na: [" + "1," * 6000 + "]\n---\n", "holds too much"),
    ("---\na: " + "x" * 70_000 + "\n---\n", "more than 64,000 characters"),
])
def test_front_matter_refuses_everything_else_without_repeating_it(text, why):
    with pytest.raises(safe.Malformed) as refused:
        safe.front_matter(text)
    # What a log would hold: the message, and whatever error came before it.
    assert why in str(refused.value) and "s3cret" not in "".join(traceback.format_exception(refused.value))


def test_a_character_that_json_writes_in_two_halves_is_one():
    assert safe.front_matter('---\ndescription: "\\ud83d\\ude80 Go"\n---\n')[0] == {"description": "\U0001f680 Go"}


@pytest.mark.parametrize("fill", [" ", "\t", "- ", "a", "*"])
def test_no_line_makes_a_message_slow(fill):
    began = time.monotonic()
    with pytest.raises(safe.Malformed, match="on line 3"):
        safe.front_matter('---\na: "b"\n' + (fill * 60_000)[:60_000] + "@\n---\n")
    assert time.monotonic() - began < 2


def test_json_is_strict_and_an_editor_file_may_be_annotated():
    assert safe.load_json('{"a": [1, "b"]}') == {"a": [1, "b"]}
    for text, why in (('{"a": 1, "a": "s3cret"}', "gives a name twice"), ('{"a": s3cret}', "not valid JSON, on line 1"),
                      ('{"a": NaN}', "not valid JSON"), ("[" * 100_000, "holds too much"), ("//x\n{}", "not valid JSON"),
                      ('{"a": ' + "9" * 5_000 + "}", "holds too much")):
        with pytest.raises(safe.Malformed) as refused:
            safe.load_json(text)
        assert why in str(refused.value) and "s3cret" not in str(refused.value)
    annotated = '// servers\n{"servers": {/* one */ "a": {"url": "https://x//y", "note": "a, ] /* b */"},}, // last\n}'
    assert safe.load_json(annotated, comments=True) == {"servers": {"a": {"url": "https://x//y", "note": "a, ] /* b */"}}}
    with pytest.raises(safe.Malformed):
        safe.load_json('{"a": 1 /* never closed', comments=True)


def test_removing_comments_takes_one_pass_whatever_the_file_holds():
    began = time.monotonic()
    for text in (",/*" * 160_000, "," * 480_000, '"' * 480_000, ",\n" * 240_000 + "]", "/" * 480_000):
        with pytest.raises(safe.Malformed):
            safe.load_json(text, comments=True)
    assert time.monotonic() - began < 5


def test_bytes_become_text_or_say_why_not():
    assert safe.text_of("﻿one\r\ntwo\rthree".encode()) == "one\ntwo\nthree"
    for data, why in ((b"\xff\xfe", "is not UTF-8 text"), (b"a\0b", "is not a text file")):
        with pytest.raises(safe.Malformed, match=why):
            safe.text_of(data)
