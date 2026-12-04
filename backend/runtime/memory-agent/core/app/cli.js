import { resolve } from 'node:path';
import { parseArgs } from './parse-args.js';
import { createAgent } from './create-agent.js';
export async function runCli(argv, env, io, agentFactory = createAgent) {
    try {
        const options = parseArgs(argv);
        if (options.help) {
            io.write(usage());
            return 0;
        }
        const apiKey = env.DEEPSEEK_API_KEY?.trim();
        if (apiKey === undefined || apiKey.length === 0) {
            throw new Error('DEEPSEEK_API_KEY is required to run the agent');
        }
        const baseUrl = options.baseUrl ?? env.DEEPSEEK_BASE_URL;
        const model = options.model ?? env.DSH_MODEL;
        const agent = agentFactory({
            apiKey,
            dataDir: resolve(options.dataDir ?? env.MOYIN_AGENT_DATA_DIR ?? '.data/sessions'),
            ...(baseUrl === undefined ? {} : { baseUrl }),
            ...(model === undefined ? {} : { model }),
        });
        const result = await agent.run(options.prompt, options.sessionId === undefined ? {} : { sessionId: options.sessionId });
        if (result.finalResponse.length > 0)
            io.write(`${result.finalResponse}\n`);
        if (result.finishReason === 'max_steps') {
            io.error(`Stopped after ${result.steps} model steps without a final response.\n`);
            return 2;
        }
        return 0;
    }
    catch (error) {
        io.error(`${error instanceof Error ? error.message : String(error)}\n`);
        return 1;
    }
}
export function usage() {
    return [
        'moyin-agent-core',
        '',
        'Usage: npm run dev -- [options] <prompt>',
        '',
        'Options:',
        '  --session <id>       Reuse a persisted session',
        '  --model <name>       Model name (default: deepseek-v4-flash)',
        '  --base-url <url>     API base URL (default: https://api.deepseek.com)',
        '  --data-dir <path>    Session directory (default: .data/sessions)',
        '  --help               Show this help',
        '',
    ].join('\n');
}
//# sourceMappingURL=cli.js.map