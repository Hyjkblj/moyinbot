import { expandPatchWithParts } from "./semantic-parts.js"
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
const out = expandPatchWithParts(src, () => parts)
ok("derives parts", out.length === 4)
ok("keeps sourcePredicate", out[1].content.qualifiers.sourcePredicate === "field-1796314991673")
ok("keeps derivedFrom", out[1].content.qualifiers.derivedFrom === "fact1")
ok("uses canonical predicate", out[1].content.predicate === "enrollment_year")
ok("derived value correct", out[2].content.value === "软件工程")
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
