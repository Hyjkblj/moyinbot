import assert from "node:assert/strict"
import { createPatchPreparer, expandPatchWithParts } from "./semantic-parts.js"
let failed = 0
const ok = (name, cond) => { if (!cond) failed++; console.log(cond ? "PASS" : "FAIL", name) }
const src = [{ localRef: "fact1", memoryType: "fact",
  content: { category: "fact", subjectLocalRef: "ent1", predicate: "field-1796314991673", value: "24软件工程3班" },
  evidenceRefs: ["e1"], sourceSessionRefs: ["s1"] }]
const parts = [
  { predicate: "enrollment_year", label: "入学年份", value: "24", span: [0,2] },
  { predicate: "major_name", label: "专业名称", value: "软件工程", span: [2,6] },
  { predicate: "class_index", label: "班级序号", value: "3班", span: [6,8] },
]
const out = await expandPatchWithParts(src, async () => parts)
ok("derives parts", out.length === 4)
ok("keeps sourcePredicate", out[1].content.qualifiers.sourcePredicate === "field-1796314991673")
ok("keeps derivedFrom", out[1].content.qualifiers.derivedFrom === "fact1")
ok("uses canonical predicate", out[1].content.predicate === "enrollment_year")
ok("derived value correct", out[2].content.value === "软件工程")
const existing = { ...src[0], validFrom: "2026-01-01T00:00:00Z", validUntil: "2027-01-01T00:00:00Z",
  content: { ...src[0].content, subjectMemoryRef: "student", qualifiers: { label: "班级名" } } }
delete existing.content.subjectLocalRef
const patch = { memories: [existing], relations: [], continuations: [], baseRevisions: {} }
let calls = 0
const prepare = createPatchPreparer({ model: "test", provider: { async complete(request) {
  calls++
  assert.equal(request.model, "test")
  assert.deepEqual(request.tools, [])
  assert.match(request.messages[0].content, /班级名/)
  return { content: JSON.stringify({ parts }) }
} } })
const expanded = await prepare(patch)
assert.deepEqual(await prepare(patch), expanded)
assert.equal(calls, 1)
assert.equal(expanded.memories.length, 4)
assert.equal(expanded.memories[0].content.value, "24软件工程3班")
const major = expanded.memories[2]
assert.equal(major.content.subjectMemoryRef, "student")
assert.equal(major.content.value, "软件工程")
assert.deepEqual(major.content.qualifiers.span, [2, 6])
for (const key of ["validFrom", "validUntil", "sourceSessionRefs", "evidenceRefs"])
  assert.deepEqual(major[key], existing[key])
assert.deepEqual(await expandPatchWithParts([major], () => assert.fail("Recursive derivation")), [major])
assert.deepEqual(await expandPatchWithParts(src, async () => parts, 3), src)
const unavailable = createPatchPreparer({ provider: { async complete() { throw new Error("offline") } } })
assert.deepEqual((await unavailable(patch)).memories.map(m => m.content.value), ["24软件工程3班"])
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
if (failed) process.exitCode = 1
