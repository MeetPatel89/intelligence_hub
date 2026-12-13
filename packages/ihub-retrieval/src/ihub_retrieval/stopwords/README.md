# Stop words

Words left out of a search query. Documents are indexed whole.

`english.stop` is the Snowball English stop list, copied unchanged from
PostgreSQL 17 (`tsearch_data/english.stop`), where it serves the `english`
text search configuration. Do not edit it: replace it with a newer copy.
Snowball is distributed under the 3-clause BSD licence, copyright (c) 2001
M. F. Porter and (c) 2002 Richard Boulton. PostgreSQL is distributed under the
PostgreSQL Licence.

`requests.stop` holds the words people use to ask for something ("show",
"list", "how many") or to stand for what they ask about ("which ones"). The
Snowball list leaves them in because they carry meaning in ordinary prose. It
is the only word list this project maintains. One word per line, lower case.
