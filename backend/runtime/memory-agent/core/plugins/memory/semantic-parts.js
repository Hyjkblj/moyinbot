/** Split a composite student value into minimal semantic parts using the model. */

const PREDICATE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/u
const REF_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/u

export function verifyParts(original, payload, allowed) {
  const rows = payload && payload.parts
  if (!Array.isArray(rows) || rows.length > 8 || rows.length < 2) return []
  const accepted = []
  for (const row of rows) {
    if (!row || typeof row !== "object") return []
    const { predicate, label, value, span } = row
    if (typeof predicate !== "string" || !PREDICATE_PATTERN.test(predicate) || !allowed.includes(predicate)) return []
    if (typeof label !== "string" || !label.trim() || label.length > 64) return []
    if (typeof value !== "string" || !value.trim() || value.trim() !== value || value.length > 512) return []
    if (!Array.isArray(span) || span.length !== 2 || span.some(n => typeof n !== "number" || !Number.isInteger(n))) return []
    const [start, end] = span
    if (start < 0 || end > original.length || start >= end) return []
    if (original.slice(start, end) !== value) return []
    if (original.indexOf(value) !== original.lastIndexOf(value)) return []
    if (value === original) return []
    accepted.push({ predicate, label, value, span: [start, end] })
  }
  accepted.sort((a, b) => a.span[0] - b.span[0])
  let cursor = 0
  for (const part of accepted) {
    if (part.span[0] !== cursor) return []
    cursor = part.span[1]
  }
  return cursor === original.length ? accepted : []
}

/** Return spans when `value` is exactly covered by the given units, else null. */
export function composeFromUnits(value, units) {
  if (typeof value !== "string" || !value || !Array.isArray(units) || units.length === 0) return null
  const spans = []
  let cursor = 0
  for (const unit of units) {
    if (typeof unit !== "string" || !unit) continue
    if (!value.startsWith(unit, cursor)) continue
    spans.push([cursor, cursor + unit.length])
    cursor += unit.length
  }
  if (spans.length === 0 || cursor !== value.length) return null
  return spans
}

/** Build a legal localRef for a derived part; REF forbids hyphens. */
export function partLocalRef(localRef, predicate) {
  if (typeof localRef !== "string" || typeof predicate !== "string") return undefined
  const candidate = localRef + ":" + predicate
  return REF_PATTERN.test(candidate) ? candidate : undefined
}

/** True when every part can be rebuilt from already-known minimal units. */
export function partsAlreadyKnown(value, knownUnits) {
  return composeFromUnits(value, knownUnits) !== null
}
/**
 * Append derived fact entries for composite values in one validated patch.
 * `lookupParts(value)` returns verified parts or null; unknown units skip derivation.
 */
export function expandPatchWithParts(memories, lookupParts, maxTotal = 40) {
  if (!Array.isArray(memories)) return memories
  const derived = []
  const seen = new Set(memories.map(m => m && m.localRef).filter(Boolean))
  for (const memory of memories) {
    const content = memory && memory.content
    if (!content || content.category !== "fact") continue
    const value = content.value
    if (typeof value !== "string" || value.length < 2 || value.length > 2000) continue
    if (!content.subjectLocalRef) continue
    const parts = lookupParts(value)
    if (!Array.isArray(parts) || parts.length < 2) continue
    for (const part of parts) {
      if (memories.length + derived.length >= maxTotal) return memories.concat(derived)
      const localRef = partLocalRef(memory.localRef, part.predicate)
      if (!localRef || seen.has(localRef)) continue
      seen.add(localRef)
      derived.push({
        localRef,
        memoryType: memory.memoryType,
        content: {
          category: "fact",
          subjectLocalRef: content.subjectLocalRef,
          predicate: part.predicate,
          value: part.value,
          qualifiers: { derivedFrom: memory.localRef, sourcePredicate: typeof content.predicate === "string" ? content.predicate : undefined, label: part.label, span: part.span },
        },
        evidenceRefs: memory.evidenceRefs,
        sourceSessionRefs: memory.sourceSessionRefs,
      })
    }
  }
  return derived.length === 0 ? memories : memories.concat(derived)
}
/**
 * Build a lookupParts callback backed by a model completion.
 * Returns null for any value the model cannot split into verified parts.
 */
export function createPartLookup(complete, allowedPredicates, timeoutMs) {
  const allowed = Array.isArray(allowedPredicates) ? allowedPredicates.slice(0, 64) : []
  const cache = new Map()
  return async function lookupParts(value) {
    if (typeof value !== "string" || value.length < 2 || value.length > 2000 || allowed.length === 0) return null
    if (cache.has(value)) return cache.get(value)
    try {
      const prompt = buildDecompositionPrompt(value, allowed)
      const reply = await complete(prompt, AbortSignal.timeout(timeoutMs ?? 20000))
      const text = typeof reply === "string" ? reply : String(reply?.content ?? "")
      const match = text.match(/\{[\s\S]*\}/)
      const parts = match ? verifyParts(value, JSON.parse(match[0]), allowed) : []
      const result = parts.length >= 2 ? parts : null
      cache.set(value, result)
      return result
    } catch {
      cache.set(value, null)
      return null
    }
  }
}
/** Canonical predicates; the model may only emit these. Kept in sync with the Python domain list. */
export const CANONICAL_PREDICATES = Object.freeze([
  "major_name", "college_name", "class_name", "class_index", "enrollment_year", "grade_name",
  "campus_name", "student_no", "student_status", "enrollment_date", "graduation_date",
  "study_length", "study_form", "education_level", "birth_date", "gender", "ethnicity",
  "native_place", "political_status", "phone_number", "id_card_number", "mailing_address",
  "dormitory", "gpa", "total_credits", "assessment_score", "assessment_count", "thesis_category",
])
/** Single source of truth for the semantic decomposition prompt. */
export function buildDecompositionPrompt(value, allowed) {
  return [
    "You split a Chinese student record value into minimal semantic parts.",
    "Only use predicates from this list: " + allowed.join(", "),
    "Every part value MUST be a contiguous, unique substring of the original value.",
    'Return JSON only: {"parts":[{"predicate":"...","label":"...","value":"...","span":[start,end]}]}',
    "Parts must be ordered by position, must not overlap, and must cover the whole value.",
    'Never return the original value as a single part. If it cannot be split, return {"parts":[]}.',
    "Value: " + value,
  ].join("\n")
}
/** Stamp a decision rule id on every fact that lacks one. */
export function stampRuleIds(memories, canonicalPredicates) {
  if (!Array.isArray(memories)) return memories
  const known = new Set(Array.isArray(canonicalPredicates) ? canonicalPredicates : CANONICAL_PREDICATES)
  let changed = false
  const stamped = memories.map((memory) => {
    const content = memory && memory.content
    if (!content || content.category !== "fact") return memory
    const qualifiers = content.qualifiers && typeof content.qualifiers === "object" ? content.qualifiers : {}
    if (typeof qualifiers.ruleId === "string" && qualifiers.ruleId) return memory
    changed = true
    const ruleId = typeof content.predicate === "string" && known.has(content.predicate) ? "D-01" : "D-10"
    return { ...memory, content: { ...content, qualifiers: { ...qualifiers, ruleId } } }
  })
  return changed ? stamped : memories
}
