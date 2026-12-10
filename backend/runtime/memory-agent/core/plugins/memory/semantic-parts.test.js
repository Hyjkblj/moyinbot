import { verifyParts, composeFromUnits, partLocalRef, partsAlreadyKnown } from "./semantic-parts.js"
const ALLOWED = ["major_name","enrollment_year","class_name","class_index"]
let failed = 0
const ok = (name, cond) => { if (!cond) failed++; console.log(cond ? "PASS" : "FAIL", name) }
ok("accepts valid split", verifyParts("24软件工程3班", { parts: [
  { predicate: "enrollment_year", label: "入学年份", value: "24", span: [0,2] },
  { predicate: "major_name", label: "专业名称", value: "软件工程", span: [2,6] },
  { predicate: "class_index", label: "班级序号", value: "3班", span: [6,8] }]}, ALLOWED).length === 3)
ok("rejects unknown predicate", verifyParts("24软件工程3班", { parts: [
  { predicate: "hacked", label: "x", value: "24", span: [0,2] },
  { predicate: "major_name", label: "y", value: "软件工程3班", span: [2,8] }]}, ALLOWED).length === 0)
ok("compose exact", JSON.stringify(composeFromUnits("软件工程3班", ["软件工程","3班"])) === "[[0,4],[4,6]]")
ok("compose gap", composeFromUnits("24软件工程3班", ["软件工程","3班"]) === null)
ok("partLocalRef legal", partLocalRef("fact-1", "major_name") === "fact-1:major_name")
ok("partLocalRef shape ok", /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/.test(partLocalRef("fact-1","major_name")))
ok("already known true", partsAlreadyKnown("软件工程3班", ["软件工程","3班"]) === true)
ok("already known false", partsAlreadyKnown("24软件工程3班", ["软件工程","3班"]) === false)
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
