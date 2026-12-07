export interface LlmProvider {
  complete(request: unknown, options?: { signal?: AbortSignal }): Promise<unknown>
}
