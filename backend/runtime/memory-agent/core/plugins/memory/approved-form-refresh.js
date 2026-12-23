import { randomUUID } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { freezeMemoryTaskScope, REF } from './protocol.js';
import { createPythonMemoryGateway } from './python-gateway.js';
function record(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        ? value : undefined;
}
/** Rebuild exact text facts for one operator-selected approved form submission. */
export async function refreshApprovedForm(request, gateway, signal) {
    const scope = freezeMemoryTaskScope(request.scope);
    const { submissionId, sequence, fieldIds } = request;
    const [sessionRef] = scope.authorizedSessionRefs;
    if (!sessionRef || scope.authorizedSessionRefs.length !== 1 || scope.bindingRef !== undefined
        || !Number.isSafeInteger(sequence) || sequence < 1 || sequence > scope.sourceWatermarks[sessionRef]
        || typeof submissionId !== 'string' || !REF.test(submissionId)
        || !Array.isArray(fieldIds) || fieldIds.length < 1 || fieldIds.length > 19
        || new Set(fieldIds).size !== fieldIds.length
        || fieldIds.some(id => typeof id !== 'string' || !id.trim() || id.length > 100)) {
        throw new TypeError('Invalid approved form refresh request');
    }
    const page = await gateway.getSessionEvents({ sessionRef, fromSeq: sequence, throughSeq: sequence }, scope, signal);
    const data = record(page.data);
    const events = data?.events;
    const event = Array.isArray(events) && events.length === 1 ? record(events[0]) : undefined;
    const source = record(event?.sourceRef);
    const answers = record(record(event?.payload)?.payloadSnapshot);
    const eventId = event?.eventId;
    if ((page.status !== 'ok' && page.status !== 'partial') || data?.sessionRef !== sessionRef
        || event?.sessionType !== 'moyin_flow_task' || event.eventType !== 'flow.node_submitted'
        || event.actor !== 'student' || event.sessionSeq !== sequence || source?.submissionId !== submissionId
        || typeof eventId !== 'string' || !page.evidenceRefs?.includes(eventId) || !answers) {
        throw new Error('Approved form evidence is unavailable');
    }
    const strictGraph = typeof scope.taxonomyVersion === 'string' || typeof scope.taxonomyHash === 'string';
    let taxonomy;
    if (strictGraph) {
        if (typeof gateway.getEntityTaxonomy !== 'function')
            throw new Error('Entity taxonomy is unavailable');
        const taxonomyResponse = await gateway.getEntityTaxonomy({}, scope, signal);
        taxonomy = record(taxonomyResponse?.data);
        if (taxonomyResponse?.status !== 'ok' || taxonomy?.taxonomyVersion !== scope.taxonomyVersion
            || taxonomy?.taxonomyHash !== scope.taxonomyHash)
            throw new Error('Entity taxonomy is stale');
    }
    const sourceEvidence = new Map((Array.isArray(data?.sourceEvidence) ? data.sourceEvidence : [])
        .filter(item => item?.evidenceRef === eventId && item?.locator?.fieldId)
        .map(item => [item.locator.fieldId, item]));
    if (strictGraph && fieldIds.some(fieldId => !sourceEvidence.has(fieldId)))
        throw new Error('Approved form source spans are unavailable');
    const evidence = { evidenceRefs: [eventId], sourceSessionRefs: [sessionRef] };
    const subjectLocalRef = randomUUID();
    const patch = {
        baseRevisions: {}, relations: [], continuations: [],
        memories: [
            { localRef: subjectLocalRef, memoryType: 'fact', ...evidence, content: {
                    category: 'entity', entityType: 'moyin_form_submission', name: 'Approved form submission',
                    identifiers: { submission: submissionId },
                }, ...(strictGraph ? { evidenceSpans: [{ sourceEvidenceRef: sourceEvidence.get(fieldIds[0]).sourceEvidenceRef,
                    span: [0, sourceEvidence.get(fieldIds[0]).codePointLength], unit: 'unicode_codepoint' }] } : {}) },
            ...fieldIds.map(fieldId => {
                const value = Object.hasOwn(answers, fieldId) ? answers[fieldId] : undefined;
                if (typeof value !== 'string' || !value.trim() || [...value].length > 2000) {
                    throw new Error('Approved form field has no reusable text');
                }
                return { localRef: randomUUID(), memoryType: 'fact', ...evidence, content: {
                        category: 'fact', subjectLocalRef, predicate: fieldId, value, qualifiers: { source: 'approved_form' },
                    }, ...(strictGraph ? { evidenceSpans: [{ sourceEvidenceRef: sourceEvidence.get(fieldId).sourceEvidenceRef,
                        span: [0, [...value].length], unit: 'unicode_codepoint' }] } : {}) };
            }),
        ],
    };
    const validated = await gateway.validateMemoryPatch(patch, scope, signal);
    const handle = record(validated.data);
    if (validated.status !== 'ok' || typeof handle?.validatedPatchRef !== 'string'
        || typeof handle.validationHash !== 'string')
        throw new Error('Approved form validation failed');
    const commit = { validatedPatchRef: handle.validatedPatchRef, validationHash: handle.validationHash,
        operationId: scope.operationId };
    let committed = await gateway.commitMemoryPatch(commit, scope, signal);
    if (committed.retryable)
        committed = await gateway.commitMemoryPatch(commit, scope, signal);
    const receipt = record(committed.data);
    if (committed.status !== 'ok' || receipt?.operationStatus !== 'committed'
        || receipt.operationId !== scope.operationId || receipt.validationHash !== commit.validationHash) {
        throw new Error('Approved form commit was not confirmed');
    }
    return fieldIds.length;
}
async function main() {
    const chunks = [];
    let size = 0;
    for await (const chunk of process.stdin) {
        const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        size += bytes.length;
        if (size > 16_384)
            throw new TypeError('Approved form refresh request exceeds limit');
        chunks.push(bytes);
    }
    const backendDirectory = process.env.MOYIN_BACKEND_DIRECTORY;
    const pythonExecutable = process.env.MOYIN_BACKEND_PYTHON;
    if (!backendDirectory || !pythonExecutable)
        throw new TypeError('Approved form refresh runtime is not configured');
    const request = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const fieldCount = await refreshApprovedForm(request, createPythonMemoryGateway({ backendDirectory, pythonExecutable }), AbortSignal.timeout(70_000));
    process.stdout.write(JSON.stringify({ fieldCount }));
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
    main().catch(() => {
        process.stderr.write('Approved form refresh failed.\n');
        process.exitCode = 1;
    });
}
//# sourceMappingURL=approved-form-refresh.js.map
