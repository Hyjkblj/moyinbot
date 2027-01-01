import { Agent } from '../../core/agent/agent.js';
import { SystemPromptBuilder } from '../../core/system-prompt/builder.js';
import { ToolRegistry } from '../../core/tools/registry.js';
import { freezeMemoryTaskScope, normalizeMemoryResult } from './protocol.js';
import { registerMemoryTools } from './tools.js';
import { MEMORY_BYTES_PER_RESULT } from './types.js';
import { createPatchPreparer } from './semantic-parts.js';
import { tryStructuredForm } from './structured-form.js';
import { buildSkillPrompt } from '../skills/loader.js';
import { unifiedEntities } from './unified-entities.js';

function record(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value) ? value : undefined;
}

/** Deterministic extraction for the canonical unified-task response projection. */
async function tryUnifiedTaskForm(options, scope, tools) {
    const sessionRef = options.sourceSessionRef;
    if (!sessionRef?.startsWith('unified-task-') || scope.bindingRef
        || !scope.authorizedSessionRefs.includes(sessionRef)) return false;
    const call = async (name, input) => JSON.parse(await tools.execute(
        { name, arguments: JSON.stringify(input) }, { signal: options.signal ?? new AbortController().signal }));
    const page = await call('get_session_events', { sessionRef, throughSeq: scope.sourceWatermarks[sessionRef] });
    const data = record(page.data);
    const events = Array.isArray(data?.events) ? data.events : [];
    const event = events.length === 1 ? record(events[0]) : undefined;
    const source = record(event?.sourceRef);
    const answers = record(record(event?.payload)?.payloadSnapshot);
    const answer = answers?.response;
    const evidence = (Array.isArray(data?.sourceEvidence) ? data.sourceEvidence : [])
        .find(item => item?.evidenceRef === event?.eventId);
    if (page.status !== 'ok' || page.coverage !== 'complete' || data.sessionRef !== sessionRef
        || event?.sessionType !== 'moyin_unified_task' || event.eventType !== 'flow.node_submitted'
        || typeof event.eventId !== 'string' || !source?.submissionId
        || typeof answer !== 'string' || !answer.trim() || !evidence?.sourceEvidenceRef
        || typeof evidence.codePointLength !== 'number') return false;
    const taxonomyResponse = await call('get_entity_taxonomy', {});
    if (taxonomyResponse.status !== 'ok'
        || taxonomyResponse.data?.taxonomyVersion !== scope.taxonomyVersion
        || taxonomyResponse.data?.taxonomyHash !== scope.taxonomyHash) return false;
    const span = { sourceEvidenceRef: evidence.sourceEvidenceRef,
        span: [0, [...answer].length], unit: 'unicode_codepoint' };
    const patch = {
        baseRevisions: {}, relations: [], continuations: [], memories: [
            { localRef: 'submission', memoryType: 'fact', evidenceRefs: [event.eventId],
                sourceSessionRefs: [sessionRef], content: {
                    category: 'entity', entityType: 'moyin_form_submission',
                    name: 'Approved form submission', identifiers: { submission: source.submissionId },
                }, evidenceSpans: [span] },
            { localRef: 'response', memoryType: 'fact', evidenceRefs: [event.eventId],
                sourceSessionRefs: [sessionRef], content: {
                    category: 'fact', subjectLocalRef: 'submission', predicate: 'response', value: answer,
                    qualifiers: { source: 'approved_form' },
                }, evidenceSpans: [span] },
        ],
    };
    patch.memories.push(...await unifiedEntities(options, taxonomyResponse.data, answer,
        { evidenceRefs: [event.eventId], sourceSessionRefs: [sessionRef] }, evidence.sourceEvidenceRef));
    const validated = await call('validate_memory_patch', patch);
    const handle = record(validated.data);
    if (validated.status !== 'ok' || typeof handle?.validatedPatchRef !== 'string'
        || typeof handle.validationHash !== 'string') return false;
    const committed = await call('commit_memory_patch', {
        validatedPatchRef: handle.validatedPatchRef, validationHash: handle.validationHash,
        operationId: scope.operationId,
    });
    return committed.status === 'ok' && committed.data?.operationStatus === 'committed'
        && committed.data.operationId === scope.operationId
        && committed.data.validationHash === handle.validationHash;
}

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
    // A model's final text cannot turn rejected tools or incomplete reads into a successful no-op.
    let hasUnresolvedTools = false;
    const executeTool = tools.execute.bind(tools);
    tools.execute = async (...args) => {
        const raw = await executeTool(...args);
        const result = normalizeMemoryResult(JSON.parse(raw));
        if (result.status !== 'ok' || result.coverage !== 'complete') hasUnresolvedTools = true;
        return raw;
    };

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
        if (await tryUnifiedTaskForm(options, scope, tools)) {
            if (options.metrics) options.metrics.mode = 'structured_form';
            return { finishReason: receipts.length ? 'completed' : 'incomplete',
                completion: receipts.length ? 'committed' : 'incomplete', commitReceipts: receipts, hasUnresolvedTools,
                ...(pendingCommit === undefined ? {} : { pendingCommit }) };
        }
        // The host-built form patch already contains verified parts. Only agent proposals need a second pass.
        if (await tryStructuredForm(options, scope, tools)) {
            return { finishReason: receipts.length ? 'completed' : 'incomplete',
                completion: receipts.length ? 'committed' : 'incomplete', commitReceipts: receipts, hasUnresolvedTools,
                ...(pendingCommit === undefined ? {} : { pendingCommit }) };
        }
        if (options.metrics && options.sourceSessionRef)
            options.metrics.mode = options._structuredAttempted ? 'fallback' : 'agent';
        prepareAgentPatch = createPatchPreparer(options);
        const agentResult = await runAgent(options, scope, tools);
        return { ...agentResult, completion: receipts.length > 0 ? 'committed' : 'incomplete', commitReceipts: receipts, hasUnresolvedTools,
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
