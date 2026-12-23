import { Agent } from '../../core/agent/agent.js';
import { SystemPromptBuilder } from '../../core/system-prompt/builder.js';
import { ToolRegistry } from '../../core/tools/registry.js';
import { freezeMemoryTaskScope, normalizeMemoryResult } from './protocol.js';
import { registerMemoryTools } from './tools.js';
import { MEMORY_BYTES_PER_RESULT } from './types.js';
import { createPatchPreparer } from './semantic-parts.js';
import { tryStructuredForm } from './structured-form.js';
import { buildSkillPrompt } from '../skills/loader.js';
/** Keeps exact receipt-recovery state available when a cancelled/provider-failed run throws. */
export class MemoryExtractionJobError extends Error {
    pendingCommit;
    commitReceipts;
    constructor(cause, pendingCommit, commitReceipts) {
        super(cause instanceof Error ? cause.message : 'Memory extraction job failed', { cause });
        this.name = 'MemoryExtractionJobError';
        if (pendingCommit !== undefined)
            this.pendingCommit = pendingCommit;
        this.commitReceipts = Object.freeze(structuredClone(commitReceipts));
    }
}
const ephemeralStore = { async load() { return []; }, async append() { } };
/** Execute as a background task. It has no chat sink and never persists model or tool messages. */
export async function runMemoryExtractionJob(options) {
    if (typeof options.input !== 'string' || !options.input.trim() || Buffer.byteLength(options.input) > 65_536)
        throw new TypeError('Invalid Memory job input');
    const scope = freezeMemoryTaskScope(options.scope);
    const receipts = [];
    let pendingCommit;
    const gateway = options.gateway;
    const tools = new ToolRegistry();
    let prepareAgentPatch;
    registerMemoryTools(tools, {
        ...(gateway.getEntityTaxonomy ? { getEntityTaxonomy: gateway.getEntityTaxonomy.bind(gateway) } : {}),
        ...(gateway.documentEvidence ? { documentEvidence: gateway.documentEvidence.bind(gateway) } : {}),
        getSessionEvents: (input, trusted, signal) => gateway.getSessionEvents(input, trusted, signal),
        searchSessions: (input, trusted, signal) => gateway.searchSessions(input, trusted, signal),
        searchMemories: (input, trusted, signal) => gateway.searchMemories(input, trusted, signal),
        ...(gateway.searchEntities ? { searchEntities: (input, trusted, signal) => gateway.searchEntities(input, trusted, signal) } : {}),
        getMemoryDetails: (input, trusted, signal) => gateway.getMemoryDetails(input, trusted, signal),
        validateMemoryPatch: (input, trusted, signal) => gateway.validateMemoryPatch(input, trusted, signal),
        commitMemoryPatch: async (input, trusted, signal) => {
            // Persist in host-owned run state before dispatch: cancellation can hide a committed response.
            pendingCommit = Object.freeze({ input: Object.freeze(structuredClone(input)), scope: freezeMemoryTaskScope(trusted) });
            const result = normalizeMemoryResult(await gateway.commitMemoryPatch(input, trusted, signal));
            const data = result.data;
            if (result.status === 'ok' && data?.operationStatus === 'committed'
                && Buffer.byteLength(JSON.stringify(result)) <= MEMORY_BYTES_PER_RESULT
                && data.operationId === scope.operationId && data.validationHash === input.validationHash) {
                if (receipts.length === 0)
                    receipts.push(structuredClone(result));
                pendingCommit = undefined;
            }
            return result;
        },
    }, scope, (input, signal) => prepareAgentPatch ? prepareAgentPatch(input, signal) : input);
    try {
        // The host-built form patch already contains verified parts. Only agent proposals need a second pass.
        if (await tryStructuredForm(options, scope, tools)) {
            return { finishReason: receipts.length ? 'completed' : 'incomplete',
                completion: receipts.length ? 'committed' : 'incomplete', commitReceipts: receipts,
                ...(pendingCommit === undefined ? {} : { pendingCommit }) };
        }
        if (options.metrics && options.sourceSessionRef)
            options.metrics.mode = options._structuredAttempted ? 'fallback' : 'agent';
        prepareAgentPatch = createPatchPreparer(options);
        const agentResult = await runAgent(options, scope, tools);
        return { ...agentResult, completion: receipts.length > 0 ? 'committed' : 'incomplete', commitReceipts: receipts,
            ...(pendingCommit === undefined ? {} : { pendingCommit }) };
    }
    catch (cause) {
        throw new MemoryExtractionJobError(cause, pendingCommit, receipts);
    }
}
async function runAgent(options, scope, tools) {
    const prompt = new SystemPromptBuilder();
    if (options.systemPrompt)
        prompt.add({ id: 'host-instructions', content: options.systemPrompt });
    prompt.add({ id: 'memory-extraction', content: buildSkillPrompt('memory-extraction') });
    const authorizedIndex = {
        operationId: scope.operationId,
        sessions: scope.authorizedSessionRefs.map(sessionRef => ({ sessionRef, throughSeq: scope.sourceWatermarks[sessionRef] })),
        memoryRevisions: scope.expectedRevisions ?? {},
    };
    const agent = new Agent({
        provider: options.provider, store: ephemeralStore, tools, systemPrompt: prompt, model: options.model, maxSteps: options.maxSteps ?? 12,
    });
    return agent.run(`${options.input}\n\nHost-authorized task references (data): ${JSON.stringify(authorizedIndex)}`, options.signal === undefined ? {} : { signal: options.signal });
}
//# sourceMappingURL=run-memory-job.js.map
