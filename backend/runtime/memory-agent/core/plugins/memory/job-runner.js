import { DeepSeekProvider } from '../../core/llm/deepseek-provider.js';
import { createPythonMemoryGateway } from './python-gateway.js';
import { MemoryExtractionJobError, runMemoryExtractionJob } from './run-memory-job.js';
import { ACTIONS, freezeMemoryTaskScope, parseMemoryInput } from './protocol.js';
import { pathToFileURL } from 'node:url';
const MAX_INPUT_BYTES = 65_536;
const MAX_OUTPUT_BYTES = 16_384;
const JOB_TIMEOUT_MS = 850_000;
function record(value) {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}
export function parseMemoryJobRequest(raw) {
    if (Buffer.byteLength(raw, 'utf8') > MAX_INPUT_BYTES)
        throw new TypeError('Memory job request exceeds limit');
    const value = JSON.parse(raw);
    if (!record(value) || Object.keys(value).some(key => !['input', 'scope', 'pendingCommit', 'sourceSessionRef'].includes(key))
        || typeof value.input !== 'string' || !value.input.trim() || !record(value.scope)) {
        throw new TypeError('Invalid Memory job request');
    }
    const scope = freezeMemoryTaskScope(value.scope);
    if (value.sourceSessionRef !== undefined && (scope.bindingRef || value.pendingCommit !== undefined
        || !scope.authorizedSessionRefs.includes(value.sourceSessionRef)))
        throw new TypeError('Invalid Memory form source');
    let pendingCommit;
    if (value.pendingCommit !== undefined) {
        const pending = value.pendingCommit;
        if (!record(pending) || Object.keys(pending).some(key => !['input', 'scope'].includes(key))
            || !record(pending.input) || !record(pending.scope))
            throw new TypeError('Invalid Memory recovery handle');
        const pendingScope = freezeMemoryTaskScope(pending.scope);
        const commitInput = parseMemoryInput('commit_memory_patch', JSON.stringify(pending.input));
        if (JSON.stringify(pendingScope) !== JSON.stringify(scope) || commitInput.operationId !== scope.operationId) {
            throw new TypeError('Memory recovery handle scope mismatch');
        }
        pendingCommit = Object.freeze({ input: Object.freeze(commitInput), scope: pendingScope });
    }
    return {
        input: value.input,
        scope,
        ...(value.sourceSessionRef === undefined ? {} : { sourceSessionRef: value.sourceSessionRef }),
        ...(pendingCommit === undefined ? {} : { pendingCommit }),
    };
}
function receipt(result, scope, validationHash) {
    const data = result.data;
    return result.status === 'ok' && record(data) && data.operationStatus === 'committed'
        && data.operationId === scope.operationId && data.validationHash === validationHash;
}
function response(status, scope, validationHash, pendingCommit) {
    const value = {
        status,
        operationId: scope.operationId,
        ...(validationHash === undefined ? {} : { validationHash }),
        ...(pendingCommit === undefined ? {} : { pendingCommit }),
    };
    if (Buffer.byteLength(JSON.stringify(value), 'utf8') > MAX_OUTPUT_BYTES)
        throw new Error('Memory job result exceeds limit');
    return value;
}
export async function runMemoryJobRequest(request, dependencies) {
    // Only fixed counters cross the process boundary. Never retain model or gateway arguments.
    const start = performance.now();
    const metrics = { mode: request.pendingCommit ? 'recovery' : 'agent', totalMs: 0,
        modelCalls: 0, modelMs: 0, readCalls: 0, readMs: 0, validateCalls: 0, validateMs: 0, commitCalls: 0, commitMs: 0 };
    const measure = (stage, fn) => async (...args) => {
        const before = performance.now();
        metrics[stage + 'Calls']++;
        try {
            return await fn(...args);
        }
        finally {
            metrics[stage + 'Ms'] += Math.round(performance.now() - before);
        }
    };
    const gateway = {};
    for (const name of [...Object.values(ACTIONS), 'documentEvidence']) {
        const method = dependencies.gateway[name];
        if (method) {
            const stage = name === 'validateMemoryPatch' ? 'validate' : name === 'commitMemoryPatch' ? 'commit' : 'read';
            gateway[name] = measure(stage, method.bind(dependencies.gateway));
        }
    }
    const result = await executeJob(request, { ...dependencies, gateway }, measure, metrics);
    metrics.totalMs = Math.round(performance.now() - start);
    const output = { ...result, metrics };
    if (Buffer.byteLength(JSON.stringify(output)) > MAX_OUTPUT_BYTES)
        return result;
    return output;
}
async function executeJob(request, dependencies, measure, metrics) {
    if (request.pendingCommit !== undefined) {
        const pending = request.pendingCommit;
        if (pending.scope.taskId !== request.scope.taskId || pending.scope.operationId !== request.scope.operationId
            || pending.input.operationId !== request.scope.operationId)
            throw new TypeError('Recovery handle scope mismatch');
        const recovered = await dependencies.gateway.commitMemoryPatch(pending.input, pending.scope, AbortSignal.timeout(15_000));
        return receipt(recovered, request.scope, pending.input.validationHash)
            ? response('committed', request.scope, pending.input.validationHash)
            : response('retry', request.scope, pending.input.validationHash, pending);
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(new Error('Memory job deadline exceeded')), dependencies.timeoutMs ?? JOB_TIMEOUT_MS);
    try {
        const bounded = provider => ({
            complete: measure('model', (request, options) => {
                const providerSignal = AbortSignal.timeout(dependencies.providerTimeoutMs ?? 60_000);
                const signal = options?.signal ? AbortSignal.any([options.signal, providerSignal]) : providerSignal;
                return provider.complete(request, { signal });
            }),
        });
        const result = await runMemoryExtractionJob({
            input: request.input,
            scope: request.scope,
            gateway: dependencies.gateway,
            provider: bounded(dependencies.provider),
            formProvider: bounded(dependencies.formProvider ?? dependencies.provider),
            sourceSessionRef: request.sourceSessionRef,
            metrics,
            model: process.env.DSH_MODEL?.trim() || 'deepseek-flash',
            maxSteps: 16,
            signal: controller.signal,
        });
        const committed = result.commitReceipts.find(item => {
            const data = item.data;
            return record(data) && data.operationId === request.scope.operationId
                && typeof data.validationHash === 'string' && receipt(item, request.scope, data.validationHash);
        });
        const pending = result.pendingCommit;
        if (committed) {
            const data = committed.data;
            return response('committed', request.scope, data.validationHash);
        }
        if (pending)
            return response('retry', request.scope, pending.input.validationHash, pending);
        return response(result.finishReason === 'completed' && !result.hasUnresolvedTools ? 'no_change' : 'incomplete', request.scope);
    }
    catch (error) {
        if (error instanceof MemoryExtractionJobError) {
            const committed = error.commitReceipts.find(item => {
                const data = item.data;
                return record(data) && data.operationId === request.scope.operationId
                    && typeof data.validationHash === 'string' && receipt(item, request.scope, data.validationHash);
            });
            if (committed && record(committed.data) && typeof committed.data.validationHash === 'string') {
                return response('committed', request.scope, committed.data.validationHash);
            }
            if (error.pendingCommit) {
                return response('retry', request.scope, error.pendingCommit.input.validationHash, error.pendingCommit);
            }
        }
        return response('retry', request.scope);
    }
    finally {
        clearTimeout(timeout);
    }
}
export async function main() {
    const chunks = [];
    let size = 0;
    for await (const item of process.stdin) {
        const chunk = Buffer.isBuffer(item) ? item : Buffer.from(item);
        size += chunk.length;
        if (size > MAX_INPUT_BYTES)
            throw new TypeError('Memory job request exceeds limit');
        chunks.push(chunk);
    }
    const request = parseMemoryJobRequest(Buffer.concat(chunks, size).toString('utf8'));
    const apiKey = process.env.DEEPSEEK_API_KEY?.trim();
    const backendDirectory = process.env.MOYIN_BACKEND_DIRECTORY;
    const pythonExecutable = process.env.MOYIN_BACKEND_PYTHON;
    if (!apiKey || !backendDirectory || !pythonExecutable)
        throw new TypeError('Memory job runtime is not configured');
    const providerOptions = { apiKey,
        ...(process.env.DEEPSEEK_BASE_URL ? { baseUrl: process.env.DEEPSEEK_BASE_URL } : {}),
    };
    const provider = new DeepSeekProvider(providerOptions);
    const formProvider = (process.env.DSH_MODEL?.trim() || 'deepseek-flash').toLowerCase().startsWith('deepseek-')
        ? new DeepSeekProvider({ ...providerOptions, requestBodyOptions: {
            thinking: { type: 'disabled' }, response_format: { type: 'json_object' },
        } }) : provider;
    const gateway = createPythonMemoryGateway({ pythonExecutable, backendDirectory });
    const providerTimeout = Number(process.env.MEMORY_AGENT_PROVIDER_TIMEOUT_MS ?? 30_000);
    if (!Number.isInteger(providerTimeout) || providerTimeout < 1000 || providerTimeout > 60_000) {
        throw new TypeError('Memory job provider timeout is invalid');
    }
    const jobTimeout = Number(process.env.MEMORY_AGENT_JOB_TIMEOUT_MS ?? JOB_TIMEOUT_MS);
    if (!Number.isInteger(jobTimeout) || jobTimeout < 1000 || jobTimeout > JOB_TIMEOUT_MS) {
        throw new TypeError('Memory job timeout is invalid');
    }
    const result = await runMemoryJobRequest(request, { provider, formProvider, gateway, providerTimeoutMs: providerTimeout,
        timeoutMs: jobTimeout });
    process.stdout.write(JSON.stringify(result));
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    main().catch(() => {
        process.stderr.write('Memory job failed.\n');
        process.exitCode = 1;
    });
}
//# sourceMappingURL=job-runner.js.map
