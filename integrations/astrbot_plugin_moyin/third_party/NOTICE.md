# Third-party code

`persistent_memory_lancedb.py` is copied from the Persistent Memory AstrBot
plugin v0.4.2 at commit `79498f85cf852f2e0f42fb6ac4ae3ee4c1cbbf14`.

It is distributed under the MIT License. The original license text is in
`PERSISTENT_MEMORY_LICENSE`. Moyin changes are isolated to
`persistent_memory_adapter.py`, which enforces a student scope and treats the
LanceDB data as a rebuildable derived index.
