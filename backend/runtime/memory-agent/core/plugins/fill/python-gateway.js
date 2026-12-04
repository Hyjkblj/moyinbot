import { spawn } from 'node:child_process';
import { failure, freezeFillTaskScope, normalizeFillResult, parseFillInput } from './protocol.js';
import { FILL_BYTES_PER_RESULT, FILL_TIMEOUT_MS } from './types.js';
const FILL_BYTES_PER_REQUEST = 16 * 1024;
function callPython(options, request, signal) {
    signal.throwIfAborted();
    if (Buffer.byteLength(request) > FILL_BYTES_PER_REQUEST)
        return Promise.resolve(failure('limit_exceeded', 'request_bytes'));
    return new Promise((resolve, reject) => {
        let child;
        try {
            child = spawn(options.pythonExecutable, ['-B', '-m', 'app.services.memory_agent_fill_gateway'], {
                cwd: options.backendDirectory, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
            });
        }
        catch {
            resolve(failure('unavailable', 'process_start_failed', true));
            return;
        }
        let settled = false;
        const chunks = [];
        let bytes = 0;
        const finish = (result) => {
            if (settled)
                return;
            settled = true;
            clearTimeout(timer);
            signal.removeEventListener('abort', abort);
            if (result === undefined)
                reject(signal.reason);
            else
                resolve(result);
        };
        const kill = () => { try {
            child.kill('SIGKILL');
        }
        catch { /* Already exited. */ } };
        const abort = () => { kill(); finish(); };
        const timer = setTimeout(() => {
            kill();
            finish(failure('retryable', 'timeout', true));
        }, FILL_TIMEOUT_MS);
        const unavailable = (code) => {
            kill();
            finish(failure('unavailable', code, true));
        };
        signal.addEventListener('abort', abort, { once: true });
        child.once('error', () => unavailable('process_start_failed'));
        child.stdin.on('error', () => unavailable('stdin_failure'));
        child.stdout.on('error', () => unavailable('stdout_failure'));
        child.stdout.on('data', (chunk) => {
            if (settled)
                return;
            bytes += chunk.length;
            if (bytes > FILL_BYTES_PER_RESULT) {
                kill();
                finish(failure('limit_exceeded', 'result_bytes'));
                return;
            }
            chunks.push(chunk);
        });
        child.once('close', code => {
            if (settled)
                return;
            if (signal.aborted) {
                finish();
                return;
            }
            if (code !== 0) {
                unavailable('process_failed');
                return;
            }
            try {
                const reply = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks, bytes)));
                finish(normalizeFillResult(reply));
            }
            catch {
                unavailable('invalid_gateway_result');
            }
        });
        if (signal.aborted) {
            abort();
            return;
        }
        child.stdin.end(request);
    });
}
export function createPythonFillGateway(hostOptions) {
    const options = { ...hostOptions };
    if (typeof options.pythonExecutable !== 'string' || !options.pythonExecutable.trim()
        || typeof options.backendDirectory !== 'string' || !options.backendDirectory.trim()) {
        throw new TypeError('Invalid Python Fill gateway options');
    }
    function request(action, value, hostScope, signal) {
        signal.throwIfAborted();
        let requestBody;
        try {
            const scope = freezeFillTaskScope(hostScope);
            const input = parseFillInput(action, JSON.stringify(value));
            requestBody = JSON.stringify({ action, input, scope });
        }
        catch {
            return Promise.resolve(failure('invalid_request', 'invalid_gateway_request'));
        }
        return callPython(options, requestBody, signal);
    }
    return {
        getFillTarget: (scope, signal) => request('get_fill_target', {}, scope, signal),
        inspectWorkbook: (scope, signal) => request('inspect_workbook', {}, scope, signal),
        resolveMemoryVariables: (input, scope, signal) => request('resolve_memory_variables', input, scope, signal),
        previewFillPatch: (input, scope, signal) => request('preview_fill_patch', input, scope, signal),
    };
}
//# sourceMappingURL=python-gateway.js.map