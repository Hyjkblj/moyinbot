export class ToolRegistry {
  register<Input>(tool: {
    name: string
    description: string
    parameters: Record<string, unknown>
    parseArguments(raw: string): Input
    execute(input: Input, scope?: unknown): unknown | Promise<unknown>
  }): void
}
