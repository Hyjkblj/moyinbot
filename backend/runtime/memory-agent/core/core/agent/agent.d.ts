export interface AgentOptions {
  provider: { complete(request: unknown, options?: { signal?: AbortSignal }): Promise<unknown> }
  store: { load(sessionId: string): Promise<unknown[]>; append(sessionId: string, messages: unknown[]): Promise<void> }
  tools: unknown
  systemPrompt: unknown
  model: string
  maxSteps: number
}

export class Agent {
  constructor(options: AgentOptions)
  run(input: string, options?: { sessionId?: string; signal?: AbortSignal }): Promise<unknown>
}
