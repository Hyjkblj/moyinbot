import { Agent } from '../core/agent/agent.js';
import { DeepSeekProvider } from '../core/llm/deepseek-provider.js';
import { DEFAULT_AGENT_PRESET } from '../core/preset/defaults.js';
import { JsonlSessionStore } from '../core/session/jsonl-session-store.js';
import { SystemPromptBuilder } from '../core/system-prompt/builder.js';
import { ToolRegistry } from '../core/tools/registry.js';
export function createAgent(options) {
    const systemPrompt = new SystemPromptBuilder();
    systemPrompt.add({ id: 'default', content: DEFAULT_AGENT_PRESET.systemPrompt });
    return new Agent({
        provider: new DeepSeekProvider({ apiKey: options.apiKey, baseUrl: options.baseUrl ?? DEFAULT_AGENT_PRESET.baseUrl }),
        store: new JsonlSessionStore(options.dataDir ?? '.data/sessions'),
        tools: new ToolRegistry(),
        systemPrompt,
        model: options.model ?? DEFAULT_AGENT_PRESET.model,
        maxSteps: options.maxSteps ?? DEFAULT_AGENT_PRESET.maxSteps,
    });
}
//# sourceMappingURL=create-agent.js.map