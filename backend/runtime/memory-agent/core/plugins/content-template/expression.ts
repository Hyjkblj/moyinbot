import type { Expr, VariableValue } from './types.ts'
import { TemplateError } from './types.ts'

interface Token { value: string; kind: 'variable' | 'string' | 'number' | 'word' | 'symbol' }
const UNKNOWN = Symbol('unknown')
type Result = string | number | boolean | string[] | typeof UNKNOWN
const MAX_TOKENS = 256

export function parseExpression(source: string, variable: (name: string) => void): Expr {
  const tokens: Token[] = []
  let offset = 0
  while (offset < source.length) {
    const text = source.slice(offset)
    const space = /^\s+/u.exec(text)
    if (space) { offset += space[0].length; continue }
    const ref = /^\{\{\s*([^{}|]+?)\s*\}\}/u.exec(text)
    const quoted = /^"(?:[^"\\]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"/u.exec(text)
    const number = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/u.exec(text)
    const word = /^[\p{L}_][\p{L}\p{N}_]*/u.exec(text)
    const symbol = /^(?:==|!=|>=|<=|[><()[\],])/u.exec(text)
    const match = ref ?? quoted ?? number ?? word ?? symbol
    if (!match) throw new TemplateError('条件中存在不支持的表达式', 1, offset + 1)
    tokens.push({ kind: ref ? 'variable' : quoted ? 'string' : number ? 'number' : word ? 'word' : 'symbol',
      value: ref ? ref[1]!.trim() : match[0] })
    offset += match[0].length
    if (tokens.length > MAX_TOKENS) throw new TemplateError('条件表达式过长')
  }
  let at = 0
  const peek = (value: string) => tokens[at]?.value === value
  const take = (value: string) => { if (!peek(value)) throw new TemplateError('条件缺少 ' + value); at++ }
  function primary(depth: number): Expr {
    if (depth > 20) throw new TemplateError('条件表达式嵌套过深')
    const token = tokens[at++]
    if (!token) throw new TemplateError('条件表达式不完整')
    if (token.value === '(') { const expr = or(depth + 1); take(')'); return expr }
    if (token.value === '[') {
      const values: string[] = []
      while (!peek(']')) {
        const item = tokens[at++]
        if (item?.kind !== 'string') throw new TemplateError('列表仅支持固定文本')
        values.push(JSON.parse(item.value) as string)
        if (values.length > 50) throw new TemplateError('列表最多 50 项')
        if (!peek(',')) break
        at++
      }
      take(']'); return { kind: 'literal', value: values }
    }
    if (token.kind === 'string') return { kind: 'literal', value: JSON.parse(token.value) as string }
    if (token.kind === 'number') {
      const value = Number(token.value)
      if (!Number.isFinite(value)) throw new TemplateError('条件数值必须有限')
      return { kind: 'literal', value }
    }
    if (token.kind === 'word' && ['true', 'false'].includes(token.value)) return { kind: 'literal', value: token.value === 'true' }
    if (['exists', 'missing', 'conflicted', 'unavailable'].includes(token.value) && peek('(')) {
      at++
      const argument = tokens[at++]
      if (!argument || !['variable', 'word'].includes(argument.kind)) throw new TemplateError('状态函数需要变量')
      variable(argument.value); take(')')
      return { kind: 'call', name: token.value as 'exists', variable: argument.value }
    }
    if (token.kind === 'variable' || token.kind === 'word') {
      if (['and', 'or', 'not', 'in'].includes(token.value)) throw new TemplateError('变量名称无效')
      variable(token.value); return { kind: 'variable', name: token.value }
    }
    throw new TemplateError('条件操作数无效')
  }
  function compare(depth: number): Expr {
    let expr = primary(depth)
    const op = tokens[at]?.value
    if (op && ['==', '!=', '>', '>=', '<', '<=', 'in', 'not'].includes(op)) {
      at++
      if (op === 'not') take('in')
      expr = { kind: 'binary', op: op === 'not' ? 'not in' : op, left: expr, right: primary(depth) }
    }
    return expr
  }
  function not(depth: number): Expr { if (peek('not')) { at++; return { kind: 'not', child: not(depth + 1) } }; return compare(depth) }
  function and(depth: number): Expr {
    let expr = not(depth)
    while (peek('and')) { at++; expr = { kind: 'binary', op: 'and', left: expr, right: not(depth) } }
    return expr
  }
  function or(depth: number): Expr {
    let expr = and(depth)
    while (peek('or')) { at++; expr = { kind: 'binary', op: 'or', left: expr, right: and(depth) } }
    return expr
  }
  const result = or(0)
  if (at !== tokens.length) throw new TemplateError('条件包含不支持的操作或未闭合标记')
  return result
}

export function evaluateExpression(expr: Expr, values: Record<string, VariableValue>, used: Set<string>): Result {
  const valueOf = (name: string): Result => {
    used.add(name)
    const row = values[name]
    return row?.status === 'resolved' && row.value !== undefined ? row.value : UNKNOWN
  }
  switch (expr.kind) {
    case 'literal': return expr.value
    case 'variable': return valueOf(expr.name)
    case 'call': {
      used.add(expr.variable)
      const row = values[expr.variable]
      if (expr.name === 'exists') return row?.status === 'resolved' && row.value !== undefined && row.value !== ''
      if (expr.name === 'missing') return row?.status === 'missing'
      if (expr.name === 'conflicted') return row?.status === 'conflicted'
      return !row || ['unavailable', 'stale', 'forbidden', 'ambiguous'].includes(row.status)
    }
    case 'not': { const value = evaluateExpression(expr.child, values, used); return typeof value === 'boolean' ? !value : UNKNOWN }
    case 'binary': {
      const left = evaluateExpression(expr.left, values, used)
      if (expr.op === 'and' && left === false) return false
      if (expr.op === 'or' && left === true) return true
      const right = evaluateExpression(expr.right, values, used)
      if (expr.op === 'and') return right === false ? false : left === true && right === true ? true : UNKNOWN
      if (expr.op === 'or') return right === true ? true : left === false && right === false ? false : UNKNOWN
      if (left === UNKNOWN || right === UNKNOWN) return UNKNOWN
      if (expr.op === 'in' || expr.op === 'not in') {
        if (typeof left !== 'string' || !Array.isArray(right)) return UNKNOWN
        return expr.op === 'in' ? right.includes(left) : !right.includes(left)
      }
      if (typeof left !== typeof right || Array.isArray(left) || Array.isArray(right)) return UNKNOWN
      if (expr.op === '==') return left === right
      if (expr.op === '!=') return left !== right
      const dates = typeof left === 'string' && typeof right === 'string'
        && /^\d{4}-\d{2}-\d{2}$/u.test(left) && /^\d{4}-\d{2}-\d{2}$/u.test(right)
      if (!(typeof left === 'number' && typeof right === 'number') && !dates) return UNKNOWN
      if (expr.op === '>') return left > right
      if (expr.op === '>=') return left >= right
      if (expr.op === '<') return left < right
      if (expr.op === '<=') return left <= right
      return UNKNOWN
    }
  }
}

export function expressionIsUnknown(value: unknown): boolean { return value === UNKNOWN }
/**
 * Evaluate a question condition against resolved variable values.
 * Returns true when the expression holds, false when it does not,
 * and null when any referenced variable is unavailable.
 */
export function evaluateCondition(
  source: string,
  values: Record<string, VariableValue>,
): boolean | null {
  const expr = parseExpression(source, () => {})
  const used = new Set<string>()
  const result = evaluateExpression(expr, values, used)
  if (expressionIsUnknown(result)) return null
  return result === true
}
