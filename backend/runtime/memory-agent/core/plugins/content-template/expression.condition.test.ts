import { evaluateCondition } from "./expression.ts"
let failed = 0
const ok = (n, c) => { if (!c) failed++; console.log(c ? "PASS" : "FAIL", n) }
const r = (value) => ({ status: "resolved", value })
ok("number compare true", evaluateCondition("{{score}} < 90", { score: r(85) }) === true)
ok("number compare false", evaluateCondition("{{score}} < 90", { score: r(95) }) === false)
ok("missing variable null", evaluateCondition("{{score}} < 90", {}) === null)
ok("string equality", evaluateCondition("{{major}} == \"软件工程\"", { major: r("软件工程") }) === true)
ok("exists call", evaluateCondition("exists({{name}})", { name: r("张三") }) === true)
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
