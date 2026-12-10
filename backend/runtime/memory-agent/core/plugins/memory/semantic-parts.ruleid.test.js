import { stampRuleIds } from "./semantic-parts.js"
let failed = 0
const ok = (n, c) => { if (!c) failed++; console.log(c ? "PASS" : "FAIL", n) }
const facts = [{ localRef: "f1", content: { category: "fact", predicate: "major_name", value: "软件工程" } }]
const out = stampRuleIds(facts, ["major_name"])
ok("stamps D-01 for canonical", out[0].content.qualifiers.ruleId === "D-01")
const other = [{ localRef: "f2", content: { category: "fact", predicate: "field-abc", value: "x" } }]
ok("stamps D-10 otherwise", stampRuleIds(other, ["major_name"])[0].content.qualifiers.ruleId === "D-10")
const keep = [{ localRef: "f3", content: { category: "fact", predicate: "major_name", value: "y", qualifiers: { ruleId: "D-03" } } }]
ok("keeps existing ruleId", stampRuleIds(keep, ["major_name"])[0].content.qualifiers.ruleId === "D-03")
const ent = [{ localRef: "e1", content: { category: "entity", entityType: "student", name: "n" } }]
ok("ignores entity", stampRuleIds(ent, ["major_name"])[0].content.qualifiers === undefined)
const same = [{ localRef: "f4", content: { category: "fact", predicate: "major_name", value: "z", qualifiers: { ruleId: "D-01", label: "专业" } } }]
ok("preserves other qualifiers", stampRuleIds(same, ["major_name"])[0].content.qualifiers.label === "专业")
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
