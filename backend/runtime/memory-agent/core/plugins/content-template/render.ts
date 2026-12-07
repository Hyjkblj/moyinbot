import { evaluateExpression, expressionIsUnknown } from './expression.ts'
import { TemplateError } from './types.ts'
import type { CompiledTemplate, RenderedContent, RenderedNode, TemplateNode, VariableValue, ValueType } from './types.ts'

export function normalizeValue(value: VariableValue, type: ValueType | 'auto'): VariableValue {
  if (!value || !['resolved', 'missing', 'ambiguous', 'conflicted', 'forbidden', 'unavailable', 'stale'].includes(value.status)) return { status: 'unavailable' }
  if (value.status !== 'resolved') return { status: value.status }
  const raw = value.value
  const inferred = Array.isArray(raw) ? 'text[]' : typeof raw === 'string' ? 'text' : typeof raw
  const actual = type === 'auto' ? inferred : type
  let result = raw
  if (actual === 'number' && typeof raw === 'string' && /^-?(?:\d+(?:\.\d+)?)\s*(?:分)?$/u.test(raw.trim())) result = Number(raw.trim().replace(/\s*分$/u, ''))
  if (actual === 'boolean' && typeof raw === 'string' && ['true', 'false'].includes(raw)) result = raw === 'true'
  const valid = actual === 'text' ? typeof result === 'string'
    : actual === 'number' ? typeof result === 'number' && Number.isFinite(result)
      : actual === 'boolean' ? typeof result === 'boolean'
        : actual === 'text[]' ? Array.isArray(result) && result.length <= 50 && result.every(v => typeof v === 'string')
          : actual === 'date' ? typeof result === 'string' && /^\d{4}-\d{2}-\d{2}$/u.test(result)
            && !Number.isNaN(Date.parse(result)) && new Date(result).toISOString().slice(0, 10) === result : false
  return valid ? { ...value, type: actual as ValueType, value: result! } : { status: 'unavailable' }
}

export function renderTemplate(template: CompiledTemplate, supplied: Record<string, VariableValue>): RenderedContent {
  const values: Record<string, VariableValue> = Object.create(null) as Record<string, VariableValue>
  for (const definition of template.variables) values[definition.name] = normalizeValue(supplied[definition.name] ?? { status: 'unavailable' }, definition.type)
  const nodes: RenderedNode[] = []
  const used = new Set<string>()
  function walk(items: TemplateNode[]) {
    for (const node of items) {
      if (node.kind === 'block') {
        for (const part of node.parts) {
          if (part.kind === 'markdown') {
            const previous = nodes.at(-1)
            if (previous?.kind === 'markdown') previous.text += part.text
            else nodes.push({ kind: 'markdown', text: part.text })
          } else {
            used.add(part.name)
            const value = values[part.name]!
            const text = value.status === 'resolved' && value.value !== ''
              ? Array.isArray(value.value) ? value.value.join('、') : String(value.value)
              : part.fallback ?? '未提供'
            nodes.push({ kind: 'text', text, variable: part.name })
          }
        }
      } else {
        let selected = node.otherwise
        for (const branch of node.branches) {
          const value = evaluateExpression(branch.expression, values, used)
          if (expressionIsUnknown(value)) break
          if (value === true) { selected = branch.body; break }
        }
        walk(selected)
      }
    }
  }
  walk(template.body)
  const unresolved = [...used].filter(name => values[name]?.status !== 'resolved')
  const result: RenderedContent = { format: 'memory-markdown-result-v1', nodes, usedVariables: [...used], unresolved,
    status: unresolved.length ? 'partial' : 'ready' }
  if (Buffer.byteLength(JSON.stringify(result)) > 65536) throw new TemplateError('渲染结果超过 64 KiB')
  return result
}
