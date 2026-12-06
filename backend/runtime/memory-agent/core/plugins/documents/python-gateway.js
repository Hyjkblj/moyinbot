import { spawn } from 'node:child_process';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { documentAttachments, EVIDENCE_REF_PATTERN } from './attachments.js';
import { DOCUMENT_BYTES_PER_RESULT, DOCUMENT_TIMEOUT_MS } from './types.js';
const OFFSET_AND_HASH = /^(\d{1,16})\.([a-f0-9]{64})\.([A-Za-z0-9_-]{43})$/u;
const STATUSES = new Set([
    'ok', 'forbidden', 'unavailable', 'stale_reference', 'unsupported_format', 'encrypted',
    'malformed', 'ocr_required', 'limit_exceeded', 'invalid_locator', 'invalid_cursor', 'timeout',
]);
function decodeResult(buffer) {
    const value = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(buffer));
    if (value === null || typeof value !== 'object' || Array.isArray(value))
        throw new TypeError('Invalid document result');
    const result = value;
    if (!STATUSES.has(result.status))
        throw new TypeError('Invalid document status');
    const { evidenceRef, format, parserVersion, coverage, sections, fragments, issues, nextOffset, sha256, sourceVersion } = result;
    if ((evidenceRef !== undefined && (typeof evidenceRef !== 'string' || !EVIDENCE_REF_PATTERN.test(evidenceRef)))
        || (format !== undefined && format !== null && !['docx', 'xlsx', 'xls', 'pdf', 'md', 'markdown', 'txt', 'csv', 'tsv'].includes(format))
        || (parserVersion !== undefined && (typeof parserVersion !== 'string' || parserVersion.length > 128))
        || (coverage !== undefined && coverage !== 'complete' && coverage !== 'partial')
        || (sections !== undefined && !Array.isArray(sections)) || (fragments !== undefined && !Array.isArray(fragments))
        || (issues !== undefined && !Array.isArray(issues))
        || (nextOffset !== undefined && (!Number.isSafeInteger(nextOffset) || nextOffset < 0))
        || (sha256 !== undefined && (typeof sha256 !== 'string' || !EVIDENCE_REF_PATTERN.test(sha256)))
        || (sourceVersion !== undefined && typeof sourceVersion !== 'string' && !Number.isSafeInteger(sourceVersion))) {
        throw new TypeError('Invalid document result');
    }
    return {
        status: result.status,
        ...(evidenceRef === undefined ? {} : { evidenceRef }), ...(format === undefined ? {} : { format }),
        ...(parserVersion === undefined ? {} : { parserVersion }), ...(coverage === undefined ? {} : { coverage }),
        ...(sections === undefined ? {} : { sections }), ...(fragments === undefined ? {} : { fragments }),
        ...(issues === undefined ? {} : { issues }), ...(nextOffset === undefined ? {} : { nextOffset }),
        ...(sha256 === undefined ? {} : { sha256 }), ...(sourceVersion === undefined ? {} : { sourceVersion }),
    };
}
async function callPython(pythonExecutable, backendDirectory, request, signal) {
    signal.throwIfAborted();
    if (Buffer.byteLength(request) > 8192)
        return { status: 'limit_exceeded' };
    const deadline = AbortSignal.timeout(DOCUMENT_TIMEOUT_MS);
    const combined = AbortSignal.any([signal, deadline]);
    return new Promise((resolve, reject) => {
        const child = spawn(pythonExecutable, ['-B', '-m', 'app.services.memory_document_evidence'], {
            cwd: backendDirectory, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
        });
        const chunks = [];
        let length = 0;
        let failed = false;
        const abort = () => { child.kill('SIGKILL'); };
        combined.addEventListener('abort', abort, { once: true });
        if (combined.aborted)
            abort();
        child.once('error', () => { failed = true; });
        child.stdin.on('error', () => { failed = true; });
        child.stdout.on('error', () => { failed = true; });
        child.stdout.on('data', (chunk) => {
            length += chunk.length;
            if (length > DOCUMENT_BYTES_PER_RESULT) {
                abort();
            }
            else {
                chunks.push(chunk);
            }
        });
        child.once('close', code => {
            combined.removeEventListener('abort', abort);
            if (signal.aborted)
                return reject(signal.reason);
            if (deadline.aborted)
                return resolve({ status: 'timeout' });
            if (length > DOCUMENT_BYTES_PER_RESULT)
                return resolve({ status: 'limit_exceeded' });
            if (failed || code !== 0)
                return resolve({ status: 'unavailable' });
            try {
                resolve(decodeResult(Buffer.concat(chunks, length)));
            }
            catch {
                resolve({ status: 'unavailable' });
            }
        });
        child.stdin.end(request);
    });
}
function locatorIdentity(locator) {
    if (!locator)
        return '';
    return JSON.stringify(Object.entries(locator).sort(([left], [right]) => left.localeCompare(right)));
}
/** Use only an authorized snapshot supplied by the host. The gateway is bound to that job. */
export function createPythonDocumentGateway(options) {
    const { pythonExecutable, backendDirectory, snapshot, purpose } = options;
    if (purpose !== 'memory_extraction')
        throw new TypeError('Unsupported document evidence purpose');
    const { sessionId, sessionType, subject } = snapshot.meta;
    const context = sessionType === 'moyin_flow_task' ? {
        sessionId, subject: { ...subject }, purpose, flow: { ...snapshot.meta.flow }, asOfSessionSeq: snapshot.asOfSessionSeq,
    } : null;
    const refs = new Set(documentAttachments(snapshot).map(attachment => attachment.eventId));
    const signingKey = randomBytes(32);
    async function request(action, input, signal) {
        signal.throwIfAborted();
        const { evidenceRef, cursor, locator } = input;
        if (!refs.has(evidenceRef))
            return { status: 'forbidden' };
        if (context === null)
            return { status: 'unavailable' };
        const signature = (offset, hash) => createHmac('sha256', signingKey)
            .update(JSON.stringify([action, evidenceRef, locatorIdentity(locator), offset, hash])).digest('base64url');
        let offset = 0;
        let expectedSha256;
        if (cursor !== undefined) {
            const [, offsetText, hash, tag] = OFFSET_AND_HASH.exec(cursor) ?? [];
            if (offsetText === undefined || hash === undefined || tag === undefined)
                return { status: 'invalid_cursor' };
            offset = Number(offsetText);
            if (!Number.isSafeInteger(offset) || offset < 1
                || !timingSafeEqual(Buffer.from(signature(offset, hash)), Buffer.from(tag)))
                return { status: 'invalid_cursor' };
            expectedSha256 = hash;
        }
        const { nextOffset, ...result } = await callPython(pythonExecutable, backendDirectory, JSON.stringify({
            action, context, evidenceRef, locator: locator ?? null, offset,
            ...(expectedSha256 === undefined ? {} : { expectedSha256 }),
        }), signal);
        if (result.evidenceRef !== undefined && result.evidenceRef !== evidenceRef)
            return { status: 'unavailable' };
        if (expectedSha256 !== undefined && result.sha256 !== undefined && expectedSha256 !== result.sha256) {
            return { status: 'stale_reference', coverage: 'partial' };
        }
        if (nextOffset === undefined)
            return result;
        if (result.sha256 === undefined || nextOffset <= offset)
            return { status: 'unavailable' };
        return { ...result, nextCursor: `${nextOffset}.${result.sha256}.${signature(nextOffset, result.sha256)}` };
    }
    return {
        inspect: (input, signal) => request('inspect', input, signal),
        read: (input, signal) => request('read', input, signal),
    };
}
//# sourceMappingURL=python-gateway.js.map