import { createPartLookup } from "./semantic-parts.js"
let failed = 0
const ok = (name, cond) => { if (!cond) failed++; console.log(cond ? "PASS" : "FAIL", name) }
const ALLOWED = ["major_name","enrollment_year","class_index"]
const reply = JSON.stringify({ parts: [
  { predicate: "enrollment_year", label: "入学年份", value: "24", span: [0,2] },
  { predicate: "major_name", label: "专业名称", value: "软件工程", span: [2,6] },
  { predicate: "class_index", label: "班级序号", value: "3班", span: [6,8] }]})
let calls = 0
const complete = async () => { calls++; return reply }
const lookup = createPartLookup(complete, ALLOWED, 5000)
const a = await lookup("24软件工程3班")
ok("splits value", Array.isArray(a) && a.length === 3)
ok("caches repeat", (await lookup("24软件工程3班")) && calls === 1)
const badComplete = async () => "not json"
ok("null on bad reply", (await createPartLookup(badComplete, ALLOWED, 1000)("软件工程3班")) === null)
const failComplete = async () => { throw new Error("boom") }
ok("null on error", (await createPartLookup(failComplete, ALLOWED, 1000)("软件工程3班")) === null)
ok("null when too short", (await lookup("短")) === null)
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
