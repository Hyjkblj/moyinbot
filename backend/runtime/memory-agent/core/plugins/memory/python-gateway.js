import { spawn } from 'node:child_process';
import { failure, freezeMemoryTaskScope, normalizeMemoryResult, parseMemoryInput, } from './protocol.js';
import { MEMORY_BYTES_PER_REQUEST, MEMORY_BYTES_PER_RESULT, MEMORY_TIMEOUT_MS } from './types.js';
function uncertainCommit(action, scope, code) {
    if (action !== 'commit_memory_patch')
        return failure('unavailable', code, true);
    return {
        ...failure('retryable', 'commit_outcome_unknown', true),
        data: { operationStatus: 'unknown', operationId: scope.operationId,
            recovery: 'Retry the same validatedPatchRef, validationHash and operationId to read the durable receipt.' },
    };
}
async function callPython(options, action, request, scope, signal) {
    signal.throwIfAborted();
    if (Buffer.byteLength(request) > MEMORY_BYTES_PER_REQUEST)
        return failure('limit_exceeded', 'request_bytes');
    return new Promise((resolve, reject) => {
        let settled = false;
        let child;
        try {
            child = spawn(options.pythonExecutable, ['-B', '-m', 'app.services.memory_agent_gateway'], {
                cwd: options.backendDirectory, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
            });
        }
        catch {
            resolve(uncertainCommit(action, scope, 'process_start_failed'));
            return;
        }
        const chunks = [];
        let bytes = 0;
        const finish = (result, error) => {
            if (settled)
                return;
            settled = true;
            clearTimeout(timer);
            signal.removeEventListener('abort', abort);
            if (result === undefined)
                reject(error);
            else
                resolve(result);
        };
        const kill = () => { try {
            child.kill('SIGKILL');
        }
        catch { /* Already exited. */ } };
        const abort = () => { kill(); finish(undefined, signal.reason); };
        const timer = setTimeout(() => {
            kill();
            finish(action === 'commit_memory_patch' ? uncertainCommit(action, scope, 'timeout') : failure('retryable', 'timeout', true));
        }, MEMORY_TIMEOUT_MS);
        signal.addEventListener('abort', abort, { once: true });
        if (signal.aborted) {
            abort();
            return;
        }
        child.once('error', () => finish(uncertainCommit(action, scope, 'process_start_failed')));
        child.stdin.on('error', () => { kill(); finish(uncertainCommit(action, scope, 'stdin_failure')); });
        child.stdout.on('error', () => { kill(); finish(uncertainCommit(action, scope, 'stdout_failure')); });
        child.stdout.on('data', (chunk) => {
            if (settled)
                return;
            bytes += chunk.length;
            if (bytes > MEMORY_BYTES_PER_RESULT) {
                kill();
                finish(action === 'commit_memory_patch' ? uncertainCommit(action, scope, 'result_bytes') : failure('limit_exceeded', 'result_bytes'));
                return;
            }
            chunks.push(chunk);
        });
        child.once('close', code => {
            if (settled)
                return;
            if (signal.aborted) {
                finish(undefined, signal.reason);
                return;
            }
            if (code !== 0) {
                finish(uncertainCommit(action, scope, 'process_failed'));
                return;
            }
            try {
                const decoded = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks, bytes)));
                finish(normalizeMemoryResult(decoded));
            }
            catch {
                finish(uncertainCommit(action, scope, 'invalid_gateway_result'));
            }
        });
        child.stdin.end(request);
    });
}
/**
 * Fixed local module only. Persistent cursor signatures and source authorization belong to Python.
 * The host may call commitMemoryPatch directly with the original scope and exact validated handle
 * to recover a durable receipt after the model registry has exhausted its budget or been discarded.
 * The bridge never retries a commit automatically or changes its operation identity.
 */
export function createPythonMemoryGateway(hostOptions) {
    const options = { ...hostOptions };
    if (typeof options.pythonExecutable !== 'string' || !options.pythonExecutable.trim()
        || typeof options.backendDirectory !== 'string' || !options.backendDirectory.trim())
        throw new TypeError('Invalid Python Memory gateway options');
    async function request(action, value, hostScope, signal) {
        signal.throwIfAborted();
        let input;
        let scope;
        try {
            scope = freezeMemoryTaskScope(hostScope);
            input = parseMemoryInput(action, JSON.stringify(value));
        }
        catch {
            return failure('invalid_request', 'invalid_gateway_request');
        }
        if (action === 'commit_memory_patch' && input.operationId !== scope.operationId) {
            return failure('forbidden', 'operation_scope_mismatch');
        }
        if (action === 'get_session_events') {
            const range = input;
            if (!scope.authorizedSessionRefs.includes(range.sessionRef))
                return failure('forbidden', 'unauthorized_session');
            if ((range.fromSeq ?? 0) > scope.sourceWatermarks[range.sessionRef]
                || (range.throughSeq ?? 0) > scope.sourceWatermarks[range.sessionRef])
                return failure('stale_reference', 'source_watermark_exceeded');
        }
        return callPython(options, action, JSON.stringify({ action, input, scope }), scope, signal);
    }
    return {
        getEntityTaxonomy: (input, scope, signal) => request('get_entity_taxonomy', input, scope, signal),
        documentEvidence: (action, input, scope, signal) => callPython(options, action, JSON.stringify({ action, input, scope: freezeMemoryTaskScope(scope) }), scope, signal),
        getSessionEvents: (input, scope, signal) => request('get_session_events', input, scope, signal),
        searchSessions: (input, scope, signal) => request('search_sessions', input, scope, signal),
        searchMemories: (input, scope, signal) => request('search_memories', input, scope, signal),
        searchEntities: (input, scope, signal) => request('search_entities', input, scope, signal),
        getMemoryDetails: (input, scope, signal) => request('get_memory_details', input, scope, signal),
        validateMemoryPatch: (input, scope, signal) => request('validate_memory_patch', input, scope, signal),
        commitMemoryPatch: (input, scope, signal) => request('commit_memory_patch', input, scope, signal),
    };
}
//# sourceMappingURL=python-gateway.js.map
