import { createHash } from 'node:crypto'
import { parseExpression } from './expression.ts'
import { TemplateError } from './types.ts'
import type { CompiledTemplate, Expr, Inline, TemplateNode, VariableDefinition, ValueType } from './types.js'

const NAME = /^[\p{L}_][\p{L}\p{N}_ ·-]{0,79}$/u
const TYPES = new Set(['text', 'number', 'boolean', 'date', 'text[]'])
const QUALIFIERS = new Set(['course', 'term', 'exam', 'entity', 'sourceFlowId', 'sourceNodeId'])

export function compileTemplate(source: string): CompiledTemplate {
  if (typeof source !== 'string' || Buffer.byteLength(source) > 32768) throw new TemplateError('模板最多 32 KiB')
  const variables = new Map<string, VariableDefinition>()
  const declared = new Set<string>()
  const assets = new Set<string>()
  const body: TemplateNode[] = []
  let current = body
  const stack: { node: Extract<TemplateNode, { kind: 'if' }>; parent: TemplateNode[]; hasElse: boolean }[] = []
  let conditions = 0
  let codeFence: { char: string; length: number } | undefined
  let inlineTicks = 0
  let lineNo = 0
  let previous = ''
  let pendingBoundary = false
  const variable = (raw: string) => {
    const name = raw.trim()
    if (!NAME.test(name) || ['__proto__', 'constructor', 'prototype'].includes(name)) throw new TemplateError('变量名称无效', lineNo)
    if (!variables.has(name)) variables.set(name, { name, type: 'auto', query: name, qualifiers: {} })
    if (variables.size > 50) throw new TemplateError('模板最多 50 个变量', lineNo)
  }
  const expression = (value: string): Expr => {
    try { return parseExpression(value, variable) } catch (error) {
      if (error instanceof TemplateError) throw new TemplateError(error.message, lineNo, error.column)
      throw error
    }
  }
  const addLine = (line: string, literal: boolean) => {
    const parts: Inline[] = []
    let start = 0
    let at = 0
    if (!literal && /(?:\]\([^\n)]*\{\{|<[^>]*\{\{|^\s*\[[^\]]+\]:[^\n]*\{\{)/u.test(line)) {
      throw new TemplateError('变量不能用于链接、图片地址或 HTML 属性', lineNo)
    }
    while (!literal && at < line.length) {
      if (line[at] === '`') {
        const run = /^`+/u.exec(line.slice(at))![0].length
        if (inlineTicks === 0) inlineTicks = run
        else if (inlineTicks === run) inlineTicks = 0
        at += run; continue
      }
      if (inlineTicks || line.slice(at, at + 2) !== '{{') { at++; continue }
      const close = line.indexOf('}}', at + 2)
      if (close < 0) throw new TemplateError('变量标记未闭合', lineNo, at + 1)
      if (at > start) parts.push({ kind: 'markdown', text: line.slice(start, at) })
      const raw = line.slice(at + 2, close).trim()
      const match = /^([^|]+?)(?:\s*\|\s*default\(("(?:[^"\\]|\\.)*")\))?$/u.exec(raw)
      if (!match) throw new TemplateError('变量或 default 语法无效', lineNo, at + 1)
      const name = match[1]!.trim(); variable(name)
      parts.push({ kind: 'variable', name, ...(match[2] ? { fallback: JSON.parse(match[2]) as string } : {}) })
      at = close + 2; start = at
    }
    if (start < line.length) parts.push({ kind: 'markdown', text: line.slice(start) })
    if (!parts.length) parts.push({ kind: 'markdown', text: '' })
    if (!literal && line.includes('{%')) throw new TemplateError('控制指令必须独占一行', lineNo)
    current.push({ kind: 'block', parts })
  }
  for (const line of source.split(/(?<=\n)/u)) {
    lineNo++
    const raw = line.replace(/\r?\n$/u, '')
    const fence = /^\s{0,3}(`{3,}|~{3,})(.*)$/u.exec(raw)
    if (codeFence) {
      addLine(line, true)
      if (fence && fence[1]![0] === codeFence.char && fence[1]!.length >= codeFence.length && !fence[2]!.trim()) codeFence = undefined
      previous = raw; continue
    }
    if (fence) {
      codeFence = { char: fence[1]![0]!, length: fence[1]!.length }
      addLine(line, true); previous = raw; continue
    }
    const command = /^\s*\{%\s*(.*?)\s*%\}\s*$/u.exec(raw)
    if (!command) {
      if (pendingBoundary && raw.includes('|') && raw.trim()) throw new TemplateError('条件分支不能分割表格', lineNo)
      pendingBoundary = false
      addLine(line, /^(?: {4}|\t)/u.test(line)); previous = raw; continue
    }
    if (inlineTicks) throw new TemplateError('条件指令不能分割行内代码', lineNo)
    if (previous.includes('|') && previous.trim()) throw new TemplateError('条件分支前请结束表格并空一行', lineNo)
    pendingBoundary = true
    const value = command[1]!
    if (value.startsWith('bind ')) {
      if (stack.length) throw new TemplateError('bind 必须在顶层定义', lineNo)
      const match = /^bind\s+(.+?)\s*:\s*(text\[\]|text|number|boolean|date)\s*=\s*memory\((.*)\)$/u.exec(value)
      if (!match) throw new TemplateError('bind 语法无效', lineNo)
      const name = match[1]!.trim(); variable(name)
      if (declared.has(name)) throw new TemplateError('变量重复定义', lineNo)
      declared.add(name)
      const args = match[3]!
      const queryMatch = /^\s*("(?:[^"\\]|\\.)*")/u.exec(args)
      if (!queryMatch) throw new TemplateError('memory 需要语义文本', lineNo)
      const query = JSON.parse(queryMatch[1]!) as string
      const qualifiers: Record<string, string> = {}
      let rest = args.slice(queryMatch[0].length)
      while (rest.trim()) {
        const option = /^\s*,\s*([A-Za-z]+)\s*=\s*("(?:[^"\\]|\\.)*")/u.exec(rest)
        if (!option || !QUALIFIERS.has(option[1]!) || Object.hasOwn(qualifiers, option[1]!)) throw new TemplateError('绑定限定参数无效或重复', lineNo)
        qualifiers[option[1]!] = JSON.parse(option[2]!) as string
        rest = rest.slice(option[0].length)
      }
      if (!query.trim() || query.length > 200 || Object.values(qualifiers).some(v => !v.trim() || v.length > 200)) throw new TemplateError('绑定语义或限定文本无效', lineNo)
      variables.set(name, { name, type: match[2] as ValueType, query, qualifiers })
    } else if (value.startsWith('if ')) {
      if (++conditions > 100 || stack.length >= 4) throw new TemplateError('条件超过 100 块或 4 层嵌套', lineNo)
      const node: Extract<TemplateNode, { kind: 'if' }> = { kind: 'if', branches: [{ expression: expression(value.slice(3)), body: [] }], otherwise: [] }
      current.push(node); stack.push({ node, parent: current, hasElse: false }); current = node.branches[0]!.body
    } else if (value.startsWith('elif ')) {
      const top = stack.at(-1)
      if (!top || top.hasElse) throw new TemplateError('elif 没有匹配的 if 或位于 else 后', lineNo)
      const branch = { expression: expression(value.slice(5)), body: [] as TemplateNode[] }
      top.node.branches.push(branch); current = branch.body
    } else if (value === 'else') {
      const top = stack.at(-1)
      if (!top || top.hasElse) throw new TemplateError('else 没有匹配的 if 或重复', lineNo)
      top.hasElse = true; current = top.node.otherwise
    } else if (value === 'endif') {
      const top = stack.pop()
      if (!top) throw new TemplateError('endif 没有匹配的 if', lineNo)
      current = top.parent
    } else throw new TemplateError('不支持的控制指令', lineNo)
    previous = ''
  }
  if (stack.length || codeFence) throw new TemplateError('条件或代码块未闭合', lineNo)
  // GFM links/images are static; variable values never become resource identifiers.
  for (const match of source.matchAll(/asset:\/\/([A-Za-z0-9-]+)/gu)) assets.add(match[1]!)
  const compiled: CompiledTemplate = { format: 'memory-markdown-v1', engineVersion: '1',
    sourceHash: createHash('sha256').update(source).digest('hex'), variables: [...variables.values()], body, assets: [...assets] }
  validateTypes(compiled)
  return compiled
}

function validateTypes(template: CompiledTemplate): void {
  const vars = new Map(template.variables.map(item => [item.name, item]))
  function expressionType(expr: Expr): string {
    if (expr.kind === 'variable') return vars.get(expr.name)?.type ?? 'auto'
    if (expr.kind === 'literal') return Array.isArray(expr.value) ? 'text[]' : typeof expr.value === 'string' ? 'text' : typeof expr.value
    if (expr.kind === 'call') return 'boolean'
    if (expr.kind === 'not') {
      const type = expressionType(expr.child)
      if (!['auto', 'boolean'].includes(type)) throw new TemplateError('not 需要布尔条件')
      return 'boolean'
    }
    const left = expressionType(expr.left), right = expressionType(expr.right)
    const mark = (node: Expr, type: ValueType) => {
      if (node.kind === 'variable' && vars.get(node.name)?.type === 'auto') vars.get(node.name)!.type = type
    }
    if (left === 'auto' && TYPES.has(right)) mark(expr.left, right as ValueType)
    if (right === 'auto' && TYPES.has(left)) mark(expr.right, left as ValueType)
    if (['and', 'or'].includes(expr.op)) {
      if (![left, right].every(t => ['auto', 'boolean'].includes(t))) throw new TemplateError('and/or 需要布尔条件')
    } else if (['in', 'not in'].includes(expr.op)) {
      if (!['auto', 'text'].includes(left) || !['auto', 'text[]'].includes(right)) throw new TemplateError('in 需要文本和列表')
    } else if (left !== 'auto' && right !== 'auto' && left !== right && !([left, right].every(t => ['date', 'text'].includes(t)))) {
      throw new TemplateError('条件两侧类型不一致')
    } else if (['>', '>=', '<', '<='].includes(expr.op) && ![left, right].every(t => ['auto', 'number', 'date', 'text'].includes(t))) {
      throw new TemplateError('大小比较仅支持数值或日期')
    }
    return 'boolean'
  }
  function walk(nodes: TemplateNode[]) {
    for (const node of nodes) if (node.kind === 'if') {
      for (const branch of node.branches) {
        if (!['boolean', 'auto'].includes(expressionType(branch.expression))) throw new TemplateError('if 需要布尔条件')
        walk(branch.body)
      }
      walk(node.otherwise)
    }
  }
  walk(template.body)
}
