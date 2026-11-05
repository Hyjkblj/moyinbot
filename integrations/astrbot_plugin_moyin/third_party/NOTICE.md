# Third-party code

`persistent_memory_lancedb.py` is copied from the Persistent Memory AstrBot
plugin v0.4.2 at commit `79498f85cf852f2e0f42fb6ac4ae3ee4c1cbbf14`.

It is distributed under the MIT License. The original license text is in
`PERSISTENT_MEMORY_LICENSE`. Moyin changes are isolated to
`persistent_memory_adapter.py`, which enforces a student scope and treats the
LanceDB data as a rebuildable derived index. `persistent_memory_capture.py`
contains unmodified capture filters/category helpers extracted from the same
pinned source so normal chat capture does not require optional vector packages.

`companion_reflection.py` and `automatic_companion.py` adapt the post-dialogue
reflection/action protocol as a design reference from Angel Memory commit
`5439014cdb6126aa91bbcb915f922764a108c8c8`. No AGPL Angel runtime code is copied.
Its global SoulState and cross-scope memory merge/delete are not used. Generated
actions must pass Moyin's student/binding, user-quote and version checks.
