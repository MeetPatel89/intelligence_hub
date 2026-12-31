"""An investigation answers a question about one published definition with an agent and a skill that a team keeps in
Git (docs/investigations.md).

`plan` works out what a run will use and is what both the preview and the run call. It takes the reads an agent is
given from `tools`, the definitions from `evidence` and what nobody has explained about them from `gaps`.
"""
