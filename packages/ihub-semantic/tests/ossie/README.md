# Apache Ossie fixtures

Copied from [apache/ossie](https://github.com/apache/ossie) at commit
`6d30c6c0a5dc6fea5a030acd5be609667d20a7da` (spec version `0.3.0.dev0`), under the
Apache License, Version 2.0. Do not edit them; refresh them from upstream when
`ossie.OSSIE_VERSION` changes.

| File | Upstream path | Used by |
|---|---|---|
| `valid.txt`, `invalid.txt` | `compliance/expressions/` | `test_expressions.py` |
| `ossie-schema.json` | `core-spec/ossie-schema.json` | `test_ossie.py` (model shape, optional jsonschema check) |
| `minimal.yaml`, `renamed_fields.yaml`, `tpcds_semantic_model.yaml` | `examples/` | `test_ossie.py` (import) |
