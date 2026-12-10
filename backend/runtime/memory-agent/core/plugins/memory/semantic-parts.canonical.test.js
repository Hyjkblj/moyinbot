import { CANONICAL_PREDICATES, createPartLookup } from "./semantic-parts.js"
let failed = 0
const ok = (n, c) => { if (!c) failed++; console.log(c ? "PASS" : "FAIL", n) }
ok("has major_name", CANONICAL_PREDICATES.includes("major_name"))
ok("count is 28", CANONICAL_PREDICATES.length === 28)
ok("all snake_case", CANONICAL_PREDICATES.every(p => /^[a-z][a-z0-9_]{0,63}$/.test(p)))
ok("frozen", Object.isFrozen(CANONICAL_PREDICATES))
console.log(failed === 0 ? "ALL_PASS" : "FAILED " + failed)
