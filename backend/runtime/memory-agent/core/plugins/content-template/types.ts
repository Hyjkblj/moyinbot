export type ValueType = 'text' | 'number' | 'boolean' | 'date' | 'text[]'
export type ValueStatus = 'resolved' | 'missing' | 'ambiguous' | 'conflicted' | 'forbidden' | 'unavailable' | 'stale'
export interface VariableDefinition {
  name: string
  type: ValueType | 'auto'
  query: string
  qualifiers: Record<string, string>
}
export interface VariableValue {
  status: ValueStatus
  type?: ValueType
  value?: string | number | boolean | string[]
  sourceRefs?: string[]
  sourceDescription?: string
}
export type Expr =
  | { kind: 'literal'; value: string | number | boolean | string[] }
  | { kind: 'variable'; name: string }
  | { kind: 'call'; name: 'exists' | 'missing' | 'conflicted' | 'unavailable'; variable: string }
  | { kind: 'not'; child: Expr }
  | { kind: 'binary'; op: string; left: Expr; right: Expr }
export type Inline = { kind: 'markdown'; text: string } | { kind: 'variable'; name: string; fallback?: string }
export type TemplateNode = { kind: 'block'; parts: Inline[] } | {
  kind: 'if'; branches: { expression: Expr; body: TemplateNode[] }[]; otherwise: TemplateNode[]
}
export interface CompiledTemplate {
  format: 'memory-markdown-v1'
  engineVersion: '1'
  sourceHash: string
  variables: VariableDefinition[]
  body: TemplateNode[]
  assets: string[]
}
export type RenderedNode = { kind: 'markdown'; text: string } | { kind: 'text'; text: string; variable: string }
export interface RenderedContent {
  format: 'memory-markdown-result-v1'
  nodes: RenderedNode[]
  usedVariables: string[]
  unresolved: string[]
  status: 'ready' | 'partial'
}

export class TemplateError extends Error {
  readonly line: number
  readonly column: number

  constructor(message: string, line = 1, column = 1) {
    super(message)
    this.name = 'TemplateError'
    this.line = line
    this.column = column
  }
}
