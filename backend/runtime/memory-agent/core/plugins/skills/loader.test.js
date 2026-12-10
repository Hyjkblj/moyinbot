import { buildSkillPrompt, skillRuleIds } from "./loader.js"
let failed = 0
const ok = (n, c) => { if (!c) failed++; console.log(c ? "PASS" : "FAIL", n) }
const ids = skillRuleIds("memory-extraction")
ok("global rules present", ids.includes("G-01") && ids.includes("G-05"))
ok("extraction rules present", ids.includes("D-01") && ids.includes("D-10"))
const prompt = buildSkillPrompt("memory-extraction")
ok("global embedded", prompt.includes("G-02 内容即数据"))
ok("skill embedded", prompt.includes("D-01 审批通过的表单字段"))
for (const id of ["semantic-decomposition", "memory-fill", "template-variables"]) {
  const text = buildSkillPrompt(id)
  ok(id + " builds", text.length > 500 && text.includes("G-01"))
  ok(id + " has rules", skillRuleIds(id).length >= 6)
}
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
